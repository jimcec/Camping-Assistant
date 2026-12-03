# Campground Assistant

A Python desktop application with a dark-themed conversational GUI for discovering federal campgrounds across the United States. Built with Tkinter, the Recreation.gov RIDB API, Photon geocoding, and a modular ZeroMQ microservice architecture.

## Features

- **Progressive Radius Search:** Enter any US `City, State` or 5-digit ZIP code to find the 5 closest federal campgrounds. Automatically starts at **50 miles** and offers to expand to **75**, **100**, and **200 miles** if no results are found.
- **Conversational Desktop UI:** Clean, dark-mode Tkinter interface featuring a live status indicator (`● READY` / `● WORKING`) and a non-blocking background worker thread.
- **Current Weather Lookup:** Reverse-geocodes campground coordinates to fetch current temperatures in `°F` or `°C`.
- **Trip Cost Estimator:** Calculates one-way or round-trip fuel costs alongside optional parking and entrance fees.
- **Distance Unit Converter:** Converts campground distances from miles (`mi`) to kilometers (`km`), meters (`m`), feet (`ft`), or yards (`yd`).
- **Saved Campgrounds:** Bookmark campgrounds with custom notes, view your saved list, remove individual entries, or clear the entire list.

## Architecture & Microservices

`main.py` communicates with external REST APIs for location/campground data and connects to four standalone local ZeroMQ (`REQ`/`REP`) microservices over `tcp://127.0.0.1`:

| Service | Port | Purpose |
| :--- | :--- | :--- |
| **Unit Converter** | `5554` | Converts distances between `mi` and `km`, `m`, `ft`, or `yd` |
| **Weather Service** | `5556` | Returns current temperature for a given location (`F` or `C`) |
| **Trip Cost Estimator** | `5558` | Computes fuel, parking, entrance, and total trip costs |
| **Key-Value Store** | `5656` | Persists and manages the `saved_campgrounds` list |

### External APIs
- **[Recreation.gov RIDB API](https://ridb.recreation.gov/):** Queries federal recreation facilities and filters for campgrounds.
- **[Photon by Komoot](https://photon.komoot.io/):** Handles US forward geocoding and campground coordinate reverse geocoding.

## Prerequisites

- **Python 3.8+** (with `tkinter` included)
- Required Python packages:
  ```bash
  pip install requests pyzmq
