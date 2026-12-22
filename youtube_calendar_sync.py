#!/usr/bin/env python3
import os
import sys
import time
import datetime
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# Separate scopes for YouTube and Google Calendar
YOUTUBE_SCOPES = ['https://www.googleapis.com/auth/youtube.readonly']
CALENDAR_SCOPES = ['https://www.googleapis.com/auth/calendar']

CREDENTIALS_FILE = 'credentials.json'
TOKEN_YOUTUBE = 'token_youtube.json'
TOKEN_CALENDAR = 'token_calendar.json'

def moxfield_user_agent():
    """Returns the private Moxfield API user agent (env variable or ~/.moxfield_user_agent)."""
    agent = os.environ.get('MOXFIELD_USER_AGENT')
    if agent:
        return agent
    with open(os.path.expanduser('~/.moxfield_user_agent'), encoding='utf-8') as f:
        return f.read().strip()


def queue_mac_notification(message, url="https://calendar.google.com"):
    """On the Mac, show a notification. On the bots server, queue it for poll_yt_notifications.sh.
    A click opens `url` (the server queues it as "message<TAB>url")."""
    try:
        if sys.platform == 'darwin':
            import subprocess
            subprocess.run([os.path.expanduser("~/bin/notify"), "YouTube Calendar Sync", message, url or ""])
        else:
            with open(os.path.expanduser("~/TES-YouTube-Manager/notifications_queue.txt"), "a") as f:
                f.write(message.replace("\t", " ") + ("\t" + url if url else "") + "\n")
    except Exception as e:
        print(f"Failed to send notification: {e}")

def get_service(token_file, scopes, port, api_name, api_version):
    creds = None
    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, scopes)
    
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        
        if not creds or not creds.valid:
            # Cron has no browser for the sign-in page; stop instead of waiting forever.
            if not sys.stdin.isatty():
                raise RuntimeError(f"{token_file} expired. Run this script by hand to sign in again.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, scopes)
            creds = flow.run_local_server(host='localhost', port=port, access_type='offline', prompt='consent')
            
        with open(token_file, 'w') as token:
            token.write(creds.to_json())

    return build(api_name, api_version, credentials=creds)

def get_google_services():
    print("Authenticating YouTube (select 'The EPIC Storm' channel)...")
    youtube = get_service(TOKEN_YOUTUBE, YOUTUBE_SCOPES, 52018, 'youtube', 'v3')
    
    print("Authenticating Google Calendar (select your personal email)...")
    calendar = get_service(TOKEN_CALENDAR, CALENDAR_SCOPES, 52019, 'calendar', 'v3')
    
    return youtube, calendar

def get_uploads_playlist_id(youtube):
    # Fetch channel details to get the uploads playlist ID
    channels_response = youtube.channels().list(
        mine=True,
        part='contentDetails'
    ).execute()
    
    uploads_playlist_id = channels_response['items'][0]['contentDetails']['relatedPlaylists']['uploads']
    return uploads_playlist_id

def fetch_latest_videos(youtube, playlist_id, sync_all=False):
    video_ids = []
    next_page_token = None
    
    print("Fetching video list from YouTube...")
    while True:
        playlist_response = youtube.playlistItems().list(
            playlistId=playlist_id,
            part='snippet',
            maxResults=50,
            pageToken=next_page_token
        ).execute()
        
        page_ids = [item['snippet']['resourceId']['videoId'] for item in playlist_response.get('items', [])]
        video_ids.extend(page_ids)
        
        next_page_token = playlist_response.get('nextPageToken')
        # If not syncing all history, stop after the first page (50 videos)
        if not sync_all or not next_page_token:
            break
            
    print(f"Total video IDs retrieved from YouTube: {len(video_ids)}")
    if not video_ids:
        return []
    
    # Get full details for those videos in batches of 50
    videos = []
    for i in range(0, len(video_ids), 50):
        batch_ids = video_ids[i:i+50]
        videos_response = youtube.videos().list(
            id=','.join(batch_ids),
            part='snippet,status,recordingDetails'
        ).execute()
        
        for item in videos_response.get('items', []):
            video_id = item['id']
            title = item['snippet']['title']
            
            privacy = item['status']['privacyStatus']
            publish_time_str = item['status'].get('publishAt') or item['snippet'].get('publishedAt')
            
            videos.append({
                'id': video_id,
                'title': title,
                'privacy': privacy,
                'time': publish_time_str,
                'publish_at': item['status'].get('publishAt'),
                'description': item['snippet'].get('description', ''),
                'recording_date': item.get('recordingDetails', {}).get('recordingDate'),
                'url': f"https://www.youtube.com/watch?v={video_id}"
            })
    return videos

def get_or_create_calendar(calendar_service):
    # Check if a dedicated YouTube calendar already exists
    calendar_list = calendar_service.calendarList().list().execute()
    for cal in calendar_list.get('items', []):
        if cal['summary'] == 'YouTube Schedule':
            return cal['id']
            
    # If not, create a new one
    calendar_metadata = {
        'summary': 'YouTube Schedule',
        'timeZone': 'America/New_York'
    }
    created_calendar = calendar_service.calendars().insert(body=calendar_metadata).execute()
    print(f"Created new calendar: {created_calendar['summary']}")
    return created_calendar['id']

import re

def post_moxfield_comment(video_id, description):
    """Parses Moxfield link from description and posts comment 'Watch Video: https://youtu.be/{video_id}'."""
    import urllib.request as ur
    import json
    
    m = re.search(r'moxfield\.com/decks/([a-zA-Z0-9_-]+)', description)
    deck_id = None
    if m:
        deck_id = m.group(1)
    else:
        # Resolve shortened links (e.g. links.theepicstorm.com/?c=...) to find Moxfield deck URL
        short_links = re.findall(r'https?://links\.theepicstorm\.com/[^\s#"\']+', description)
        for sl in short_links:
            req = ur.Request(sl, method='GET')
            req.add_header('User-Agent', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')
            try:
                with ur.urlopen(req, timeout=5) as resp:
                    resolved_url = resp.url
                    match = re.search(r'moxfield\.com/decks/([a-zA-Z0-9_-]+)', resolved_url)
                    if match:
                        deck_id = match.group(1)
                        print(f"Resolved shortened link {sl} to Moxfield deck {deck_id}")
                        break
            except Exception as e:
                print(f"Failed to resolve link {sl}: {e}")
                
    if not deck_id:
        return 'na'
    
    # Import decklinks to get access token safely
    import sys
    sys.path.append(os.path.expanduser('~/bin/Links'))
    try:
        import decklinks
        access = decklinks.get_moxfield_token()
    except Exception as e:
        print(f"Failed to import decklinks or get token: {e}")
        return 'false'
        
    if not access:
        print("Moxfield token not available.")
        return 'false'
        
    url = f'https://api2.moxfield.com/v1/decks/all/{deck_id}/comments'
    headers = {
        'User-Agent': moxfield_user_agent(),
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {access}'
    }
    
    # Check if comment already exists
    try:
        check_req = ur.Request(url, method='GET', headers={'User-Agent': headers['User-Agent'], 'Authorization': headers['Authorization']})
        with ur.urlopen(check_req) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            for comment in data.get('data', []):
                if video_id in comment.get('text', ''):
                    print(f"Comment for video {video_id} already exists on Moxfield deck {deck_id}.")
                    return 'true'
    except Exception as e:
        print(f"Failed to check existing comments on deck {deck_id}: {e}")

    payload = {'text': f'Watch Video: https://youtu.be/{video_id}'}
    req = ur.Request(url, data=json.dumps(payload).encode('utf-8'), method='POST', headers=headers)
    try:
        with ur.urlopen(req) as resp:
            if resp.status in (200, 201):
                print(f"Automatically posted YouTube comment on Moxfield deck {deck_id}!")
                return 'true'
    except Exception as e:
        print(f"Failed to post Moxfield comment for video {video_id}: {e}")
        return 'false'
    return 'false'

MOXFIELD_READY = os.path.exists(os.path.expanduser('~/bin/Links/decklinks.py'))

def calendar_day_link(start_time):
    """Google Calendar day view for an ISO start time, in Eastern time."""
    from zoneinfo import ZoneInfo
    day = datetime.datetime.fromisoformat(start_time.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
    return f"https://calendar.google.com/calendar/r/day/{day.year}/{day.month}/{day.day}"

def sync_videos_to_calendar(calendar_service, calendar_id, videos):
    created_count = 0
    updated_count = 0
    changed = []   # (event link, start time) of each created or updated event
    now = datetime.datetime.now(datetime.timezone.utc)
    for video in videos:
        if not video['time']:
            continue
            
        video_id = video['id']
        title = video['title']
        video_url = video['url']
        privacy = video['privacy'].capitalize()
        
        # Calculate start/end times (default to a 1-hour block for the event)
        start_time = video['time']
        dt_start = datetime.datetime.fromisoformat(start_time.replace('Z', '+00:00'))
        
        # Prepend [Scheduled] if the publish time is in the future
        if dt_start > now:
            event_title = f"[Scheduled] {title}"
        else:
            event_title = title
        dt_end = dt_start + datetime.timedelta(hours=1)
        end_time = dt_end.isoformat().replace('+00:00', 'Z')
        
        # Check if the event already exists using its private extended properties
        existing_events = calendar_service.events().list(
            calendarId=calendar_id,
            privateExtendedProperty=f"youtube_video_id={video_id}"
        ).execute()
        
        events = existing_events.get('items', [])

        # A private or unlisted video with no scheduled publish time is an upload in
        # progress (or a draft). Its only time is the upload time, so keep it off the
        # schedule until it gets a publish time.
        if video['privacy'] != 'public' and not video.get('publish_at'):
            for ev in events:
                calendar_service.events().delete(calendarId=calendar_id, eventId=ev['id']).execute()
                print(f"Removed unscheduled upload: {ev.get('summary')}")
            continue

        comment_status = None
        if events:
            event = events[0]
            comment_status = event.get('extendedProperties', {}).get('private', {}).get('moxfield_comment_posted')
            
        # Post comment immediately once the video is scheduled/synced.
        # Only where decklinks.py (the Moxfield token) exists, which is the Mac.
        if MOXFIELD_READY and (not comment_status or comment_status in ('false', 'na')):
            comment_status = post_moxfield_comment(video_id, video.get('description', ''))
            
        event_body = {
            'summary': event_title,
            'description': f"Link: {video_url}\nStatus: {privacy}",
            'start': {'dateTime': start_time, 'timeZone': 'UTC'},
            'end': {'dateTime': end_time, 'timeZone': 'UTC'},
            'extendedProperties': {
                'private': {
                    'youtube_video_id': video_id,
                    'moxfield_comment_posted': comment_status or 'na'
                }
            },
            'reminders': {
                'useDefault': False,
                'overrides': [
                    {'method': 'popup', 'minutes': 60},
                    {'method': 'popup', 'minutes': 10},
                ]
            }
        }
        
        if events:
            # Event exists — check if it needs an update
            event = events[0]
            event_id = event['id']
            
            # Update only if title, time, or comment_status changed
            current_start = event['start'].get('dateTime')
            current_summary = event.get('summary')
            current_comment_status = event.get('extendedProperties', {}).get('private', {}).get('moxfield_comment_posted')
            
            # Check existing reminders
            current_reminders = event.get('reminders', {})
            needs_reminder_update = False
            if current_reminders.get('useDefault') is not False:
                needs_reminder_update = True
            else:
                overrides = current_reminders.get('overrides', [])
                if len(overrides) != 2 or not any(o.get('minutes') == 60 for o in overrides) or not any(o.get('minutes') == 10 for o in overrides):
                    needs_reminder_update = True
            
            # Compare instants, not strings: Calendar returns '-05:00' times, YouTube returns 'Z' times.
            def as_instant(value):
                return datetime.datetime.fromisoformat(value.replace('Z', '+00:00')) if value else None
            if as_instant(current_start) != dt_start or current_summary != event_title or current_comment_status != comment_status or needs_reminder_update:
                saved = calendar_service.events().patch(
                    calendarId=calendar_id,
                    eventId=event_id,
                    body=event_body
                ).execute()
                changed.append((saved.get('htmlLink'), start_time))
                print(f"Updated: {event_title} (Moxfield comment status: {comment_status})")
                updated_count += 1
        else:
            # Event doesn't exist — create it
            saved = calendar_service.events().insert(
                calendarId=calendar_id,
                body=event_body
            ).execute()
            changed.append((saved.get('htmlLink'), start_time))
            print(f"Created event: {event_title} (Moxfield comment status: {comment_status})")
            created_count += 1
            
        # Add a tiny sleep to avoid Google Calendar API rate limits
        time.sleep(0.1)
        
    if created_count > 0 or updated_count > 0:
        # One event: open that event. More: open the day of the earliest one.
        if len(changed) == 1 and changed[0][0]:
            link = changed[0][0]
        else:
            link = calendar_day_link(min(t for _, t in changed))
        queue_mac_notification(f"YouTube Calendar Sync: {created_count} created, {updated_count} updated.", link)

def remove_deleted_videos(youtube, calendar_service, calendar_id, videos):
    """Delete schedule events whose video no longer exists on YouTube.

    Only events from the oldest fetched video onward are checked, and each
    missing ID is confirmed with the YouTube API before its event is deleted.
    """
    times = [v['time'] for v in videos if v['time']]
    if not times:
        return
    time_min = min(times).replace('+00:00', 'Z')
    fetched = {v['id'] for v in videos}
    stale, page = {}, None
    while True:
        resp = calendar_service.events().list(calendarId=calendar_id, timeMin=time_min, maxResults=2500, pageToken=page).execute()
        for ev in resp.get('items', []):
            vid = ev.get('extendedProperties', {}).get('private', {}).get('youtube_video_id')
            if vid and vid not in fetched:
                stale.setdefault(vid, []).append(ev)
        page = resp.get('nextPageToken')
        if not page:
            break
    ids = list(stale)
    for i in range(0, len(ids), 50):
        alive = {item['id'] for item in youtube.videos().list(id=','.join(ids[i:i+50]), part='id').execute().get('items', [])}
        for vid in ids[i:i+50]:
            if vid in alive:
                continue
            for ev in stale[vid]:
                calendar_service.events().delete(calendarId=calendar_id, eventId=ev['id']).execute()
                print(f"Removed event for deleted video {vid}: {ev.get('summary')}")

# --- Recorded calendar --------------------------------------------------------
# A second, public calendar with one event per public video on the day it was
# recorded. It is embedded on the theepicstorm.com Recording Queue page.
# It never includes the recording location.
# YouTube stores only a recording date, not a time, so each event is a fixed
# 2pm-3pm Eastern block instead of an all-day event.

RECORDED_CALENDAR_NAME = 'TES Recorded Videos'
RECORDED_TZ = 'America/New_York'
RECORDED_START, RECORDED_END = '14:00:00', '15:00:00'
PLAYED_ON = re.compile(r'played on:?[\s_*]*(\d{1,2})/(\d{1,2})/(\d{2,4})', re.I)

def get_or_create_recorded_calendar(calendar_service):
    for cal in calendar_service.calendarList().list().execute().get('items', []):
        if cal['summary'] == RECORDED_CALENDAR_NAME:
            return cal['id']
    created = calendar_service.calendars().insert(body={
        'summary': RECORDED_CALENDAR_NAME,
        'description': 'The day each The EPIC Storm video was recorded.',
        'timeZone': 'America/New_York'
    }).execute()
    # Public read access, so the website can embed the calendar.
    calendar_service.acl().insert(calendarId=created['id'], body={'role': 'reader', 'scope': {'type': 'default'}}).execute()
    print(f"Created new calendar: {RECORDED_CALENDAR_NAME}")
    return created['id']

def recorded_date(video):
    """The Recording date from YouTube Studio, else the 'played on' date in the description."""
    if video.get('recording_date'):
        return video['recording_date'][:10]
    m = PLAYED_ON.search(video.get('description', ''))
    if not m:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 100:
        year += 2000
    try:
        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return None

def calendar_call(request):
    """Run a Calendar API request, waiting and retrying when Google rate-limits it."""
    for attempt in range(5):
        try:
            return request.execute()
        except Exception as e:
            if attempt < 4 and ('rateLimitExceeded' in str(e) or 'Rate Limit' in str(e) or ' 403 ' in str(e) or ' 429 ' in str(e)):
                time.sleep(2 ** attempt)
                continue
            raise

def sync_recorded_calendar(calendar_service, calendar_id, videos, full_list=False):
    """Add, update, or remove recorded-day events. full_list=True also removes deleted videos."""
    existing, extras, page = {}, [], None
    while True:
        resp = calendar_service.events().list(calendarId=calendar_id, maxResults=2500, pageToken=page).execute()
        for ev in resp.get('items', []):
            vid = ev.get('extendedProperties', {}).get('private', {}).get('youtube_video_id')
            if not vid:
                continue
            if vid in existing:
                # Keep one event per video. Prefer the timed copy over an old all-day copy.
                if 'date' in existing[vid]['start'] and 'dateTime' in ev['start']:
                    existing[vid], ev = ev, existing[vid]
                extras.append(ev)
            else:
                existing[vid] = ev
        page = resp.get('nextPageToken')
        if not page:
            break

    created = updated = removed = 0
    for ev in extras:
        calendar_call(calendar_service.events().delete(calendarId=calendar_id, eventId=ev['id']))
        removed += 1
    seen = set()
    for video in videos:
        vid = video['id']
        seen.add(vid)
        day = recorded_date(video)
        ev = existing.get(vid)
        # Public videos appear, including members-only early access videos (public, with a
        # later publishAt). Private and unlisted videos stay off the public calendar.
        if video['privacy'] != 'public' or not day:
            if ev:
                calendar_call(calendar_service.events().delete(calendarId=calendar_id, eventId=ev['id']))
                removed += 1
            continue
        start_dt = f"{day}T{RECORDED_START}"
        body = {
            'summary': video['title'],
            'description': video['url'],
            'start': {'dateTime': start_dt, 'timeZone': RECORDED_TZ},
            'end': {'dateTime': f"{day}T{RECORDED_END}", 'timeZone': RECORDED_TZ},
            'transparency': 'transparent',
            'reminders': {'useDefault': False, 'overrides': []},
            'extendedProperties': {'private': {'youtube_video_id': vid}},
        }
        if not ev:
            calendar_call(calendar_service.events().insert(calendarId=calendar_id, body=body))
            created += 1
        elif ev.get('summary') != body['summary'] or ev.get('description') != body['description'] or not ev['start'].get('dateTime', '').startswith(start_dt):
            # update, not patch: a patch would keep the old all-day 'date' field next to 'dateTime'.
            calendar_call(calendar_service.events().update(calendarId=calendar_id, eventId=ev['id'], body=body))
            updated += 1
        else:
            continue
        time.sleep(0.1)

    if full_list:
        for vid, ev in existing.items():
            if vid not in seen:
                calendar_call(calendar_service.events().delete(calendarId=calendar_id, eventId=ev['id']))
                removed += 1
    print(f"Recorded calendar: {created} created, {updated} updated, {removed} removed.")

def main():
    sync_all = '--sync-all' in sys.argv
    try:
        youtube, calendar = get_google_services()
        playlist_id = get_uploads_playlist_id(youtube)
        videos = fetch_latest_videos(youtube, playlist_id, sync_all=sync_all)
        if '--recorded-only' not in sys.argv:
            calendar_id = get_or_create_calendar(calendar)
            sync_videos_to_calendar(calendar, calendar_id, videos)
            remove_deleted_videos(youtube, calendar, calendar_id, videos)
        sync_recorded_calendar(calendar, get_or_create_recorded_calendar(calendar), videos, full_list=sync_all)
        print("Sync completed successfully.")
    except Exception as e:
        print(f"Error occurred during sync: {e}")

if __name__ == '__main__':
    main()
