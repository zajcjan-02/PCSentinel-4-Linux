import json
import subprocess


def parse_events(output):
    events = []
    for line in output.splitlines():
        try:
            entry = json.loads(line)
            message = entry['MESSAGE']
            cursor = entry['__CURSOR']
            if not isinstance(message, str) or not isinstance(cursor, str) or not cursor:
                continue
            priority = int(entry['PRIORITY'])
            ts = int(entry['__REALTIME_TIMESTAMP']) / 1_000_000
            source = entry.get('SYSLOG_IDENTIFIER')
            if not 0 <= priority <= 4 or ts < 0:
                continue
            events.append(dict(ts=ts,
                               source=source if isinstance(source, str) and source else 'kernel',
                               record_id=cursor,
                               severity='critical' if priority <= 2 else 'warning',
                               message=message[:1800],
                               interpretation='Kernel journal evidence. Inspect journalctl for context.'))
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    return events


def collect_events():
    command = ['journalctl', '--system', '--since=24 hours ago', '--priority=warning',
               '--lines=100', '--output=json', '--no-pager', '--quiet', '_TRANSPORT=kernel']
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                timeout=8, check=True)
    except FileNotFoundError:
        return dict(status='unsupported', detail='journalctl is unavailable.', events=[])
    except subprocess.CalledProcessError:
        return dict(status='unavailable', detail='The system journal is unavailable. Check journal access.', events=[])
    except (OSError, subprocess.TimeoutExpired):
        return dict(status='unavailable', detail='The system journal could not be read.', events=[])
    return dict(status='ok', events=parse_events(result.stdout))
