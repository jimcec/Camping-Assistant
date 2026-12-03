import json
import math
import queue
import threading
import tkinter as tk
from tkinter import ttk

import requests
import zmq

# external api endpoints
PHOTON_URL = "https://photon.komoot.io/api/"
PHOTON_REVERSE_URL = "https://photon.komoot.io/reverse"
HEADERS = {"User-Agent": "CampgroundAssistantCLI/1.0"}

RIDB_URL = "https://ridb.recreation.gov/api/v1/facilities"
RIDB_API_KEY = "b458b8cd-82a6-4b8c-9f25-951d2223b7b1"


def haversine_miles(lat1, lon1, lat2, lon2):
    # calculate great-circle distance in miles
    r = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def geocode_us_location(query):
    # convert us city/state or zip to lat/lon via photon
    params = {"q": query, "limit": 5}
    resp = requests.get(PHOTON_URL, params=params, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    for feat in resp.json().get("features", []):
        props = feat.get("properties", {})
        if props.get("countrycode") == "US":
            lon, lat = feat["geometry"]["coordinates"]
            return float(lat), float(lon)
    return None


def reverse_geocode_location(lat, lon):
    # reverse geocode campground coords to nearest city and state
    params = {"lat": lat, "lon": lon}
    resp = requests.get(PHOTON_REVERSE_URL, params=params, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    features = resp.json().get("features", [])
    if not features:
        return None

    props = features[0].get("properties", {})
    city = (
        props.get("city")
        or props.get("town")
        or props.get("village")
        or props.get("county")
    )
    state = props.get("state", "")
    if city and state:
        return f"{city}, {state}"
    return city or state or None


def search_campgrounds(user_lat, user_lon, radius_miles):
    # query ridb api and keep only campground facilities
    headers = {
        "apikey": RIDB_API_KEY,
        "accept": "application/json",
    }

    matches = []
    seen = set()

    # check up to 3 pages (150 records) in case non-campgrounds fill page 1
    for offset in (0, 50, 100):
        params = {
            "latitude": user_lat,
            "longitude": user_lon,
            "radius": radius_miles,
            "limit": 50,
            "offset": offset,
        }
        resp = requests.get(RIDB_URL, params=params, headers=headers, timeout=10)
        resp.raise_for_status()
        records = resp.json().get("RECDATA", [])

        if not records:
            break

        for rec in records:
            ftype = (rec.get("FacilityTypeDescription") or "").strip().lower()
            if ftype != "campground":
                continue

            name = (rec.get("FacilityName") or "").strip()
            lat = rec.get("FacilityLatitude")
            lon = rec.get("FacilityLongitude")
            if not name or name in seen or not lat or not lon:
                continue

            dist = haversine_miles(user_lat, user_lon, float(lat), float(lon))
            if dist > radius_miles:
                continue

            seen.add(name)
            matches.append({
                "name": name.title(),
                "city": "Federal Campground",
                "lat": float(lat),
                "lon": float(lon),
                "distance_miles": round(dist, 1),
            })

        if len(matches) >= 10 or len(records) < 50:
            break

    matches.sort(key=lambda x: x["distance_miles"])
    return matches[:5]


def get_temperature(location, unit="F"):
    # query standalone weather microservice over zmq
    context = zmq.Context()
    socket = context.socket(zmq.REQ)
    socket.setsockopt(zmq.RCVTIMEO, 5000)
    socket.setsockopt(zmq.LINGER, 0)
    socket.connect("tcp://127.0.0.1:5556")

    socket.send_string(json.dumps({
        "action": "get_temperature",
        "location": location,
        "unit": unit,
    }))

    try:
        response = json.loads(socket.recv())
    except zmq.Again:
        response = {"success": False, "error": "Weather service is not running."}

    socket.close()
    context.term()
    return response


def estimate_trip_cost(distance, fuel_efficiency, fuel_price, parking_fee=0.0, entrance_fee=0.0):
    # query standalone trip cost microservice over zmq
    context = zmq.Context()
    socket = context.socket(zmq.REQ)
    socket.setsockopt(zmq.RCVTIMEO, 5000)
    socket.setsockopt(zmq.LINGER, 0)
    socket.connect("tcp://127.0.0.1:5558")

    payload = {
        "distance": distance,
        "fuel_efficiency": fuel_efficiency,
        "fuel_price": fuel_price,
        "parking_fee": parking_fee,
        "entrance_fee": entrance_fee,
    }
    socket.send_json(payload)

    try:
        response = socket.recv_json()
    except zmq.Again:
        response = {"status": "error", "error": "Trip cost service is not running."}

    socket.close()
    context.term()
    return response


def convert_units(value, from_unit, to_unit):
    # query standalone converter microservice over zmq
    context = zmq.Context()
    socket = context.socket(zmq.REQ)
    socket.setsockopt(zmq.RCVTIMEO, 5000)
    socket.setsockopt(zmq.LINGER, 0)
    socket.connect("tcp://127.0.0.1:5554")

    payload = {
        "type": "unit",
        "value": value,
        "from_unit": from_unit,
        "to_unit": to_unit,
    }
    socket.send_string(json.dumps(payload))

    try:
        response = socket.recv_json()
    except zmq.Again:
        response = {"error": "Converter service is not running."}

    socket.close()
    context.term()
    return response


def keystore_request(action, key, value=None):
    # query standalone key-value store microservice over zmq
    context = zmq.Context()
    socket = context.socket(zmq.REQ)
    socket.setsockopt(zmq.RCVTIMEO, 5000)
    socket.setsockopt(zmq.LINGER, 0)
    socket.connect("tcp://127.0.0.1:5656")

    payload = {"action": action, "key": key}
    if action == "set":
        payload["value"] = value

    socket.send_string(json.dumps(payload))

    try:
        response = socket.recv_json()
    except zmq.Again:
        response = {"status": "error", "message": "Key-value store service is not running."}

    socket.close()
    context.term()
    return response


# =====================================================
# Conversational Window
# =====================================================
class ConversationalWindow:
    def __init__(self, root):
        self.root = root
        self.root.title("Campground Assistant")
        self.root.geometry("760x600")
        self.root.minsize(580, 440)
        self.root.configure(bg="#0d1117")
        self.input_queue = queue.Queue()

        # palette
        bg_main = "#0d1117"
        bg_bar = "#161b22"
        bg_input = "#1c2128"
        border = "#30363d"
        fg_main = "#e6edf3"
        fg_muted = "#7d8590"
        accent = "#7ee787"

        # custom slim dark scrollbar
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Dark.Vertical.TScrollbar",
            gripcount=0,
            background="#30363d",
            darkcolor=bg_main,
            lightcolor=bg_main,
            troughcolor=bg_main,
            bordercolor=bg_main,
            arrowcolor=bg_main,
            width=8,
        )
        style.map("Dark.Vertical.TScrollbar", background=[("active", "#484f58")])

        # top header bar
        header = tk.Frame(root, bg=bg_bar, padx=22, pady=14)
        header.pack(fill=tk.X)

        tk.Label(
            header,
            text="CAMPGROUND ASSISTANT",
            font=("Cascadia Mono", 11, "bold"),
            bg=bg_bar,
            fg=fg_main,
        ).pack(side=tk.LEFT)

        self.status_label = tk.Label(
            header,
            text="● WORKING",
            font=("Cascadia Mono", 9),
            bg=bg_bar,
            fg="#d29922",
        )
        self.status_label.pack(side=tk.RIGHT)

        tk.Frame(root, bg=border, height=1).pack(fill=tk.X)

        # bottom input container pinned before body so it stays visible
        footer = tk.Frame(root, bg=bg_bar, padx=18, pady=12)
        footer.pack(side=tk.BOTTOM, fill=tk.X)

        tk.Frame(root, bg=border, height=1).pack(side=tk.BOTTOM, fill=tk.X)

        input_box = tk.Frame(
            footer,
            bg=bg_input,
            highlightbackground=border,
            highlightcolor=accent,
            highlightthickness=1,
            padx=12,
            pady=8,
        )
        input_box.pack(fill=tk.X)

        tk.Label(
            input_box,
            text="›",
            font=("Cascadia Mono", 12, "bold"),
            bg=bg_input,
            fg=accent,
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.entry = tk.Entry(
            input_box,
            font=("Cascadia Mono", 10),
            bg=bg_input,
            fg="#ffffff",
            insertbackground=accent,
            disabledbackground=bg_input,
            disabledforeground="#484f58",
            relief=tk.FLAT,
            borderwidth=0,
            state=tk.DISABLED,
        )
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.entry.bind("<Return>", self._on_submit)

        tk.Label(
            input_box,
            text="↵",
            font=("Cascadia Mono", 10),
            bg=bg_input,
            fg=fg_muted,
        ).pack(side=tk.RIGHT, padx=(8, 0))

        # transcript container fills remaining space between header and footer
        body = tk.Frame(root, bg=bg_main)
        body.pack(fill=tk.BOTH, expand=True)

        scrollbar = ttk.Scrollbar(body, orient=tk.VERTICAL, style="Dark.Vertical.TScrollbar")
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 4), pady=8)

        self.log = tk.Text(
            body,
            height=1,
            wrap=tk.WORD,
            font=("Cascadia Mono", 10),
            bg=bg_main,
            fg=fg_main,
            insertbackground=fg_main,
            selectbackground="#264f78",
            relief=tk.FLAT,
            borderwidth=0,
            padx=24,
            pady=18,
            spacing1=3,
            spacing2=2,
            spacing3=4,
            yscrollcommand=scrollbar.set,
            state=tk.DISABLED,
        )
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=self.log.yview)

        # text styling tags
        self.log.tag_config("assistant", foreground=fg_main)
        self.log.tag_config("user", foreground="#79c0ff", font=("Cascadia Mono", 10, "bold"))
        self.log.tag_config("header", foreground=accent, font=("Cascadia Mono", 10, "bold"))
        self.log.tag_config("muted", foreground=fg_muted)
        self.log.tag_config("error", foreground="#ff7b72")

        # start conversation on background thread
        threading.Thread(target=self.run_conversation, daemon=True).start()

    def _append(self, text, tag="assistant"):
        # append styled text to transcript on main thread
        self.log.config(state=tk.NORMAL)
        self.log.insert(tk.END, text, tag)
        self.log.see(tk.END)
        self.log.config(state=tk.DISABLED)

    def _set_input_state(self, state):
        # toggle input bar and header status indicator
        self.entry.config(state=state)
        if state == tk.NORMAL:
            self.status_label.config(text="● READY", fg="#7ee787")
            self.entry.focus_set()
        else:
            self.status_label.config(text="● WORKING", fg="#d29922")

    def _on_submit(self, _event):
        # capture user message and send to worker thread
        if self.entry["state"] == tk.DISABLED:
            return
        text = self.entry.get().strip()
        self.entry.delete(0, tk.END)
        self._set_input_state(tk.DISABLED)
        if text:
            self._append(f"› {text}\n\n", tag="user")
        else:
            self._append("\n", tag="user")
        self.input_queue.put(text)

    def say(self, text="", tag="assistant"):
        # print line to popup window with optional style tag
        self.root.after(0, self._append, f"{text}\n", tag)

    def ask(self, prompt):
        # show prompt and wait for user reply
        self.say(prompt, tag="muted")
        self.root.after(0, self._set_input_state, tk.NORMAL)
        return self.input_queue.get()

    def _ask_float(self, prompt, default=None):
        # prompt user for numeric input with optional default
        raw = self.ask(prompt)
        if not raw and default is not None:
            return default
        try:
            return float(raw)
        except ValueError:
            return None

    def display_campground_details(self, cg, search_location):
        # show selected campground info and offer microservice actions
        while True:
            self.say("─" * 45, tag="muted")
            self.say(f"  {cg['name']}", tag="header")
            self.say("─" * 45, tag="muted")
            self.say(f"  Type:        {cg['city']}")
            self.say(f"  Distance:    {cg['distance_miles']} miles away")
            self.say(f"  Coordinates: {cg['lat']}, {cg['lon']}")
            self.say("─" * 45, tag="muted")
            self.say("\nWhat would you like to do with this campground?")
            self.say("  1. Check current weather")
            self.say("  2. Estimate trip cost")
            self.say("  3. Convert distance units")
            self.say("  4. Save campground with a note")
            self.say("  5. Back to main menu")

            action = self.ask("\nEnter 1, 2, 3, 4, or 5:")
            if action == "1":
                unit = self.ask("Temperature unit? (F or C):").upper()
                if unit not in ("F", "C"):
                    unit = "F"

                self.say(f"Checking weather at {cg['name']}...", tag="muted")
                try:
                    cg_location = reverse_geocode_location(cg["lat"], cg["lon"])
                except Exception:
                    cg_location = None

                target_loc = cg_location or search_location
                resp = get_temperature(target_loc, unit)
                if resp.get("success"):
                    self.say(
                        f"\nCurrent temperature at {cg['name']} ({resp['location']}): "
                        f"{resp['temperature']}°{resp['unit']}\n",
                        tag="header",
                    )
                else:
                    self.say(f"\nCould not get weather: {resp.get('error')}\n", tag="error")

            elif action == "2":
                rt = self.ask(
                    f"Distance is {cg['distance_miles']} mi one-way. Calculate round-trip? (y/n):"
                ).lower()
                distance = round(cg["distance_miles"] * 2, 1) if rt == "y" else cg["distance_miles"]

                mpg = self._ask_float("Vehicle fuel efficiency (MPG):")
                price = self._ask_float("Fuel price ($ per gallon):")
                parking = self._ask_float("Parking fee in $ (press Enter for $0.00):", default=0.0)
                entrance = self._ask_float("Entrance fee in $ (press Enter for $0.00):", default=0.0)

                if None in (mpg, price, parking, entrance):
                    self.say("\nPlease enter valid numbers for cost fields.\n", tag="error")
                    continue

                self.say(f"Calculating trip cost for {distance} miles...", tag="muted")
                resp = estimate_trip_cost(distance, mpg, price, parking, entrance)
                if resp.get("status") == "ok":
                    self.say("\n─── Estimated Trip Cost ───", tag="header")
                    self.say(f"  Fuel:     ${resp['fuel_cost']:.2f}")
                    self.say(f"  Parking:  ${resp['parking_fee']:.2f}")
                    self.say(f"  Entrance: ${resp['entrance_fee']:.2f}")
                    self.say(f"  Total:    ${resp['total_cost']:.2f}\n", tag="header")
                else:
                    field = resp.get("field", "request")
                    self.say(f"\nTrip cost error ({field}): {resp.get('error')}\n", tag="error")

            elif action == "3":
                to_unit = self.ask(
                    f"Convert {cg['distance_miles']} mi to which unit? (km, m, ft, yd):"
                ).lower()
                if not to_unit:
                    continue

                self.say("Converting distance...", tag="muted")
                resp = convert_units(cg["distance_miles"], "mi", to_unit)
                if "error" not in resp:
                    self.say(
                        f"\n{resp['value']} {resp['from_unit']} = "
                        f"{resp['result']} {resp['to_unit']}\n",
                        tag="header",
                    )
                else:
                    self.say(f"\nConversion error: {resp['error']}\n", tag="error")

            elif action == "4":
                note = self.ask("Add a note for this campground (or press Enter to skip):")
                self.say("Saving campground...", tag="muted")

                existing = keystore_request("get", "saved_campgrounds")
                saved = existing.get("value", {}) if existing.get("status") == "ok" else {}

                saved[cg["name"]] = {
                    "city": cg["city"],
                    "distance_miles": cg["distance_miles"],
                    "lat": cg["lat"],
                    "lon": cg["lon"],
                    "note": note or "No note",
                }
                resp = keystore_request("set", "saved_campgrounds", saved)
                if resp.get("status") == "ok":
                    self.say(f"\nSaved '{cg['name']}' to your list!\n", tag="header")
                else:
                    self.say(f"\nCould not save: {resp.get('message')}\n", tag="error")

            elif action == "5" or not action:
                break
            else:
                self.say("Oops, please enter 1, 2, 3, 4, or 5.\n", tag="error")

    def run_search(self):
        # prompt location and run 50 -> 75 -> 100 -> 200 mile search
        raw_loc = self.ask(
            "Where are you starting from? (Enter a US City, State or ZIP code):"
        )
        if not raw_loc:
            self.say("Looks like you didn't enter a location. Let's try again!\n", tag="error")
            return

        self.say(f"Got it! Looking up '{raw_loc}'...", tag="muted")
        try:
            coords = geocode_us_location(raw_loc)
        except Exception as e:
            self.say(f"Sorry, I ran into a snag looking up that location: {e}\n", tag="error")
            return

        if not coords:
            self.say(
                f"Hmm, I couldn't find '{raw_loc}'. "
                "Try a US 'City, State' (like Traverse City, MI) or a 5-digit ZIP.\n",
                tag="error",
            )
            return

        lat, lon = coords
        radii = [50, 75, 100, 200]
        results = []

        for i, radius in enumerate(radii):
            self.say(f"Searching for campgrounds within {radius} miles...", tag="muted")
            try:
                results = search_campgrounds(lat, lon, radius)
            except Exception as e:
                self.say(f"Sorry, something went wrong while searching: {e}\n", tag="error")
                return

            if results:
                self.say(
                    f"\nGreat news! Here are the {len(results)} closest "
                    f"campgrounds within {radius} miles:\n",
                    tag="header",
                )
                break
            else:
                self.say(f"No luck within {radius} miles.")
                if i < len(radii) - 1:
                    next_radius = radii[i + 1]
                    expand = self.ask(
                        f"Would you like me to widen the search to {next_radius} miles? (y/n):"
                    ).lower()
                    if expand != "y":
                        self.say("No problem! Heading back to the main menu.\n")
                        return

        if not results:
            return

        for idx, cg in enumerate(results, 1):
            self.say(f"  {idx}. {cg['name']} ({cg['distance_miles']} mi away)")

        selection = self.ask(
            "\nWhich campground would you like to check out? "
            "(Enter a number, or press Enter to cancel):"
        )
        if selection.isdigit() and 1 <= int(selection) <= len(results):
            self.display_campground_details(results[int(selection) - 1], raw_loc)
        elif selection:
            self.say("That wasn't a valid number—heading back to the main menu.\n", tag="error")

    def run_saved_campgrounds(self):
        # view, remove, or clear saved campgrounds via keystore
        self.say("Loading saved campgrounds...", tag="muted")
        resp = keystore_request("get", "saved_campgrounds")

        if resp.get("status") != "ok" or not resp.get("value"):
            self.say("\nNo saved campgrounds yet. Search and save one first!\n", tag="muted")
            return

        saved = resp["value"]
        names = list(saved.keys())

        self.say("\n─── Saved Campgrounds ───", tag="header")
        for idx, name in enumerate(names, 1):
            info = saved[name]
            self.say(f"  {idx}. {name} ({info['distance_miles']} mi) — {info['note']}")

        self.say("\nOptions: enter a number to remove it, 'clear' to delete all, or Enter to go back.")
        choice = self.ask("Your choice:").lower()

        if not choice:
            return
        elif choice == "clear":
            del_resp = keystore_request("delete", "saved_campgrounds")
            if del_resp.get("status") == "ok":
                self.say("\nCleared all saved campgrounds.\n", tag="header")
            else:
                self.say(f"\nError: {del_resp.get('message')}\n", tag="error")
        elif choice.isdigit() and 1 <= int(choice) <= len(names):
            target = names[int(choice) - 1]
            del saved[target]
            if saved:
                upd = keystore_request("set", "saved_campgrounds", saved)
            else:
                upd = keystore_request("delete", "saved_campgrounds")
            if upd.get("status") == "ok":
                self.say(f"\nRemoved '{target}' from saved campgrounds.\n", tag="header")
            else:
                self.say(f"\nError: {upd.get('message')}\n", tag="error")
        else:
            self.say("Invalid option—heading back to the main menu.\n", tag="error")

    def run_conversation(self):
        # main conversational loop
        self.say("─" * 45, tag="muted")
        self.say("  Welcome to the Campground Assistant!", tag="header")
        self.say("  Let's find your next outdoor getaway.")
        self.say("─" * 45 + "\n", tag="muted")

        while True:
            self.say("What would you like to do?")
            self.say("  1. Search for nearby campgrounds")
            self.say("  2. View saved campgrounds")
            self.say("  3. Quit")

            choice = self.ask("\nEnter 1, 2, or 3:")
            if choice == "1":
                self.run_search()
            elif choice == "2":
                self.run_saved_campgrounds()
            elif choice == "3":
                self.say("Thanks for stopping by. Safe travels and happy camping!", tag="header")
                self.root.after(1200, self.root.destroy)
                break
            else:
                self.say("Oops, please enter 1, 2, or 3.\n", tag="error")


def main():
    root = tk.Tk()
    ConversationalWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
