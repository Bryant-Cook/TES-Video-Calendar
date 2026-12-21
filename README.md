# TES-Video-Calendar

[![Checks](https://github.com/Bryant-Cook/TES-Video-Calendar/actions/workflows/checks.yml/badge.svg)](https://github.com/Bryant-Cook/TES-Video-Calendar/actions/workflows/checks.yml)

A collection of calendar integration scripts and WooCommerce extensions for **The EPIC Storm** website, automating tutoring availability scheduling and YouTube release schedules.

## Sub-Projects

### 1. WooCommerce Tutoring Availability Tab (WordPress Plugin)
- **File**: `theepicstorm-tutoring-availability.php`
- **Description**: A WordPress plugin that injects a custom "Availability" tab containing an embedded Google Calendar directly on the WooCommerce tutoring product page (specifically for product ID 7315).

### 2. YouTube Google Calendar Synchronizer (Python Script)
- **File**: `youtube_calendar_sync.py`
- **Description**: An automation script that uses the YouTube Data API to fetch upcoming scheduled videos and live streams, and maps them directly as events on a Google Calendar.

- **Recorded calendar**: The same script also fills a public "TES Recorded Videos" calendar. Each public video, including members-only early access videos, is an all-day event on the day it was recorded. The date comes from the YouTube Studio Recording date, or from the "played on MM/DD/YY" line in the description. The recording location is never copied. The theepicstorm.com Recording Queue page (`page-templates/recording-queue.php` in the theme) embeds this calendar.
  - `python3 youtube_calendar_sync.py --sync-all --recorded-only` rebuilds it from every video and removes deleted ones.

### 3. Tutoring Event Manager (Python Script)
- **File**: `manage_tutoring.py`
- **Description**: An automation utility that interfaces with the Google Calendar API to manage, update, and format booking slots or scheduled tutoring events under Eastern Time.

## Technology Stack

- **WordPress Extension**: PHP, WooCommerce APIs
- **Google & YouTube Integrations**: Python 3, `google-auth`, `google-api-python-client`

## Configuration

Google OAuth API credentials are required for the Python scripts and are stored locally:
- `credentials.json` — Desktop app OAuth client secret from Google Cloud Console.
- `token_calendar.json` / `token_youtube.json` — OAuth user access tokens authorizing calendar writing and YouTube reading.
