#!/usr/bin/env python3
import os
import sys
import datetime
import re
from zoneinfo import ZoneInfo
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# Scopes and auth settings (reusing Calendar token)
SCOPES = ['https://www.googleapis.com/auth/calendar']
TOKEN_CALENDAR = 'token_calendar.json'
CREDENTIALS_FILE = 'credentials.json'

TZ = ZoneInfo("America/New_York")

def get_calendar_service():
    creds = None
    if os.path.exists(TOKEN_CALENDAR):
        creds = Credentials.from_authorized_user_file(TOKEN_CALENDAR, SCOPES)
        
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
                
        if not creds or not creds.valid:
            # Cron has no browser for the sign-in page; stop instead of waiting forever.
            if not sys.stdin.isatty():
                raise RuntimeError(f"{TOKEN_CALENDAR} expired. Run this script by hand to sign in again.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(host='localhost', port=52019, access_type='offline', prompt='consent')
            
        with open(TOKEN_CALENDAR, 'w') as token:
            token.write(creds.to_json())
            
    return build('calendar', 'v3', credentials=creds)

def get_or_create_tutoring_calendar(calendar_service):
    calendar_list = calendar_service.calendarList().list().execute()
    for cal in calendar_list.get('items', []):
        if cal['summary'] == 'Tutoring Availability':
            return cal['id']
            
    # Create new calendar
    calendar_metadata = {
        'summary': 'Tutoring Availability',
        'description': 'Tutoring Availability. Note: Weekend sessions (e.g. 7am-9am EST for international clients) are available by special request only.',
        'timeZone': 'America/New_York'
    }
    created_calendar = calendar_service.calendars().insert(body=calendar_metadata).execute()
    print(f"Created new calendar: {created_calendar['summary']}")
    return created_calendar['id']

def to_utc(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(datetime.timezone.utc)

# Hardcoded vacation ranges (failsafe block) where no tutoring slots should be generated
BLOCKED_RANGES = [
    (datetime.date(2026, 7, 8), datetime.date(2026, 7, 15))
]

def get_slots_for_day(date_obj):
    # Check if the date is within any blocked range
    for start_blocked, end_blocked in BLOCKED_RANGES:
        if start_blocked <= date_obj <= end_blocked:
            return []

    weekday = date_obj.weekday()  # 0 = Monday, 6 = Sunday
    slots = []
    
    if weekday > 4:  # Weekend (Saturday & Sunday)
        # Weekend morning slots: 7:00 AM to 9:00 AM
        for hour in range(7, 9):
            start_dt = datetime.datetime.combine(date_obj, datetime.time(hour, 0), tzinfo=TZ)
            end_dt = start_dt + datetime.timedelta(hours=1)
            slots.append((start_dt, end_dt, "Tutoring Slot - Available (Special Request Only)"))
    else:  # Weekdays (Monday to Friday)
        # Monday to Friday 8:00 PM to 12:00 AM (midnight)
        for hour in range(20, 24):
            start_dt = datetime.datetime.combine(date_obj, datetime.time(hour, 0), tzinfo=TZ)
            end_dt = start_dt + datetime.timedelta(hours=1)
            slots.append((start_dt, end_dt, "Tutoring Slot - Available"))
            
        # Friday additional afternoon slot: 12:00 PM to 4:00 PM
        if weekday == 4:
            for hour in range(12, 16):
                start_dt = datetime.datetime.combine(date_obj, datetime.time(hour, 0), tzinfo=TZ)
                end_dt = start_dt + datetime.timedelta(hours=1)
                slots.append((start_dt, end_dt, "Tutoring Slot - Available"))
            
    return slots

def check_conflict(slot_start, slot_end, primary_events):
    for event in primary_events:
        # Skip transparent (free) events
        if event.get('transparency') == 'transparent':
            continue
            
        start_data = event['start']
        end_data = event['end']
        
        if 'dateTime' in start_data:
            event_start = datetime.datetime.fromisoformat(start_data['dateTime'].replace('Z', '+00:00'))
            event_end = datetime.datetime.fromisoformat(end_data['dateTime'].replace('Z', '+00:00'))
        elif 'date' in start_data:
            # All-day event
            event_start = datetime.datetime.combine(
                datetime.date.fromisoformat(start_data['date']),
                datetime.time.min,
                tzinfo=TZ
            )
            event_end = datetime.datetime.combine(
                datetime.date.fromisoformat(end_data['date']),
                datetime.time.min,
                tzinfo=TZ
            )
        else:
            continue
            
        event_start_utc = to_utc(event_start)
        event_end_utc = to_utc(event_end)
        
        # Overlap check
        if event_start_utc < slot_end and event_end_utc > slot_start:
            return True
            
    return False

def find_and_move_past_events(calendar_service, new_calendar_id):
    print("\nScanning primary calendar for past tutoring events...")
    now_str = datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')
    
    page_token = None
    tutoring_events = []
    
    while True:
        events_result = calendar_service.events().list(
            calendarId='primary',
            timeMax=now_str,
            singleEvents=True,
            orderBy='startTime',
            pageToken=page_token
        ).execute()
        
        for event in events_result.get('items', []):
            title = event.get('summary', '')
            if re.search(r'\btutor(ing)?\b', title, re.IGNORECASE):
                if "infernal tutoring" in title.lower():
                    continue
                tutoring_events.append(event)
                
        page_token = events_result.get('nextPageToken')
        if not page_token:
            break
            
    print(f"Found {len(tutoring_events)} past tutoring events on your primary calendar.")
    if not tutoring_events:
        return
        
    for idx, event in enumerate(tutoring_events):
        start = event['start'].get('dateTime') or event['start'].get('date')
        print(f"[{idx+1}] {event.get('summary')} at {start} (ID: {event['id']})")
        
    if '--move-past' in sys.argv:
        print("\nMoving events to 'Tutoring Availability' calendar...")
        for event in tutoring_events:
            event_id = event['id']
            summary = event.get('summary')
            try:
                calendar_service.events().move(
                    calendarId='primary',
                    eventId=event_id,
                    destination=new_calendar_id
                ).execute()
                print(f"Moved: {summary}")
            except HttpError as e:
                if e.resp.status == 400 and "cannotChangeOrganizer" in e.content.decode():
                    print(f"Attendee restriction: Copying and deleting {summary}...")
                    new_event_body = {
                        'summary': event.get('summary'),
                        'description': event.get('description'),
                        'location': event.get('location'),
                        'start': event['start'],
                        'end': event['end']
                    }
                    # Insert in new calendar
                    calendar_service.events().insert(
                        calendarId=new_calendar_id,
                        body=new_event_body
                    ).execute()
                    # Delete from primary calendar without sending updates to organizer
                    calendar_service.events().delete(
                        calendarId='primary',
                        eventId=event_id,
                        sendUpdates='none'
                    ).execute()
                    print(f"Successfully copied & deleted: {summary}")
                else:
                    print(f"Error moving {summary}: {e}")
            except Exception as e:
                print(f"Error moving {summary}: {e}")
    else:
        print("\nThis was a DRY RUN for past events. To actually move them, run the script with: python3 manage_tutoring.py --move-past")

def delete_past_unbooked_slots(calendar_service, new_calendar_id):
    print("\nCleaning up past unbooked availability slots...")
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_str = now_utc.isoformat().replace('+00:00', 'Z')
    
    page_token = None
    deleted_count = 0
    
    while True:
        res = calendar_service.events().list(
            calendarId=new_calendar_id,
            timeMax=now_str,
            singleEvents=True,
            pageToken=page_token
        ).execute()
        
        for event in res.get('items', []):
            summary = event.get('summary', '')
            if summary in ["Tutoring Slot - Available", "Tutoring Slot - Available (Special Request Only)"]:
                end_str = event.get('end', {}).get('dateTime')
                if not end_str:
                    continue
                end_dt = datetime.datetime.fromisoformat(end_str.replace('Z', '+00:00'))
                if end_dt < now_utc:
                    try:
                        calendar_service.events().delete(
                            calendarId=new_calendar_id,
                            eventId=event['id']
                        ).execute()
                        deleted_count += 1
                        print(f"Deleted past slot: {event['start'].get('dateTime')}")
                    except Exception as e:
                        print(f"Failed to delete slot {event['id']}: {e}")
                        
        page_token = res.get('nextPageToken')
        if not page_token:
            break
            
    print(f"Deleted {deleted_count} past unbooked slots.")

def sync_availability(calendar_service, new_calendar_id):
    print("\nSyncing future availability (next 30 days)...")
    
    created_count = 0
    deleted_count = 0
    
    now_dt = datetime.datetime.now(TZ)
    start_date = now_dt.date()
    end_date = start_date + datetime.timedelta(days=30)
    
    start_utc_str = datetime.datetime.combine(start_date, datetime.time.min, tzinfo=TZ).astimezone(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')
    end_utc_str = datetime.datetime.combine(end_date, datetime.time.max, tzinfo=TZ).astimezone(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')
    
    # 1. Fetch primary events
    primary_events = []
    page_token = None
    while True:
        res = calendar_service.events().list(
            calendarId='primary',
            timeMin=start_utc_str,
            timeMax=end_utc_str,
            singleEvents=True,
            pageToken=page_token
        ).execute()
        primary_events.extend(res.get('items', []))
        page_token = res.get('nextPageToken')
        if not page_token:
            break
            
    # 2. Fetch existing tutoring events
    existing_tutoring_events = []
    page_token = None
    while True:
        res = calendar_service.events().list(
            calendarId=new_calendar_id,
            timeMin=start_utc_str,
            timeMax=end_utc_str,
            singleEvents=True,
            pageToken=page_token
        ).execute()
        existing_tutoring_events.extend(res.get('items', []))
        page_token = res.get('nextPageToken')
        if not page_token:
            break
            
    # Map existing slots by start time after filtering out invalid/conflicting ones
    slots_map = {}
    for event in existing_tutoring_events:
        summary = event.get('summary')
        start_str = event['start'].get('dateTime')
        if not start_str:
            continue
            
        dt_start = datetime.datetime.fromisoformat(start_str.replace('Z', '+00:00')).astimezone(TZ)
        dt_end = datetime.datetime.fromisoformat(event['end'].get('dateTime').replace('Z', '+00:00')).astimezone(TZ)
        date_obj = dt_start.date()
        
        # Check if placeholder event needs to be deleted (due to travel block or personal conflict)
        if summary in ["Tutoring Slot - Available", "Tutoring Slot - Available (Special Request Only)"]:
            should_delete = False
            
            # A. Check blocked ranges
            for start_blocked, end_blocked in BLOCKED_RANGES:
                if start_blocked <= date_obj <= end_blocked:
                    should_delete = True
                    break
                    
            # B. Check conflicts
            if not should_delete:
                slot_start_utc = to_utc(dt_start)
                slot_end_utc = to_utc(dt_end)
                if check_conflict(slot_start_utc, slot_end_utc, primary_events):
                    should_delete = True
                    
            if should_delete:
                print(f"Deleting invalid/conflicting slot: {dt_start.strftime('%Y-%m-%d %I:%M %p')}")
                calendar_service.events().delete(
                    calendarId=new_calendar_id,
                    eventId=event['id']
                ).execute()
                deleted_count += 1
                continue
                
        # If valid (or booked session), map it by start time
        slots_map[to_utc(dt_start).isoformat()] = event

    # Generate potential slots
    potential_slots = []
    current_date = start_date
    while current_date < end_date:
        potential_slots.extend(get_slots_for_day(current_date))
        current_date += datetime.timedelta(days=1)
        
    print(f"Generated {len(potential_slots)} potential slots for the next 30 days.")
    
    # Process slots
    for slot_start, slot_end, slot_summary in potential_slots:
        slot_start_utc = to_utc(slot_start)
        slot_end_utc = to_utc(slot_end)
        slot_start_iso = slot_start_utc.isoformat()
        
        conflict = check_conflict(slot_start_utc, slot_end_utc, primary_events)
        existing_event = slots_map.get(slot_start_iso)
        
        # If it doesn't exist and doesn't conflict, create it
        if not existing_event and not conflict:
            if slot_start_utc < datetime.datetime.now(datetime.timezone.utc):
                continue
                
            print(f"Creating slot: {slot_start.strftime('%Y-%m-%d %I:%M %p')} ({slot_summary})")
            event_body = {
                'summary': slot_summary,
                'description': 'Tutoring session slot. Book via website.',
                'start': {
                    'dateTime': slot_start_utc.isoformat().replace('+00:00', 'Z'),
                    'timeZone': 'UTC',
                },
                'end': {
                    'dateTime': slot_end_utc.isoformat().replace('+00:00', 'Z'),
                    'timeZone': 'UTC',
                }
            }
            calendar_service.events().insert(
                calendarId=new_calendar_id,
                body=event_body
            ).execute()
            created_count += 1
            
    return created_count, deleted_count

def main():
    try:
        print("Connecting to Google Calendar...")
        calendar_service = get_calendar_service()
        print("Connected.")
        
        new_calendar_id = get_or_create_tutoring_calendar(calendar_service)
        
        # 1. Past events
        find_and_move_past_events(calendar_service, new_calendar_id)
        
        # 2. Future slots
        sync_availability(calendar_service, new_calendar_id)
        
        # 3. Clean up past unbooked slots
        delete_past_unbooked_slots(calendar_service, new_calendar_id)
        
        print("\nTutoring calendar sync completed successfully!")
    except Exception as e:
        print(f"Error occurred: {e}")

if __name__ == '__main__':
    main()
