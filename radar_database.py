"""Publish a queryable SQLite archive from public Radar reports."""
from __future__ import annotations

import datetime as dt
import sqlite3
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from historical_memory import DATE_NAME
from radar_feed import REPORTS, Event, merge_occurrences, parse_occurrences
from research_search import parse_date
from topic_graph import build_reader_graph

# Keep the reports that were still active when the archive was introduced.
ARCHIVE_START = dt.date(2026, 11, 15)

SCHEMA = """
CREATE TABLE events (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    published TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE INDEX events_by_seen ON events (last_seen DESC, id);
CREATE TABLE sources (
    event_id TEXT NOT NULL REFERENCES events (id),
    url TEXT NOT NULL,
    domain TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (event_id, url)
);
CREATE INDEX sources_by_domain ON sources (domain, event_id);
CREATE TABLE observations (
    event_id TEXT NOT NULL REFERENCES events (id),
    observed_on TEXT NOT NULL,
    PRIMARY KEY (event_id, observed_on)
);
CREATE TABLE event_kinds (
    event_id TEXT NOT NULL REFERENCES events (id),
    kind TEXT NOT NULL,
    PRIMARY KEY (event_id, kind)
);
CREATE TABLE event_topics (
    event_id TEXT NOT NULL REFERENCES events (id),
    topic TEXT NOT NULL,
    subtopic TEXT NOT NULL,
    PRIMARY KEY (event_id, topic, subtopic)
);
CREATE INDEX event_topics_by_topic ON event_topics (topic, event_id);
"""


def report_date(name: PurePosixPath, day: dt.date) -> dt.date | None:
    if len(name.parts) != 2 or name.parts[0] not in REPORTS:
        return None
    match = DATE_NAME.fullmatch(name.name)
    date = parse_date(match[1]) if match else None
    return date if date and ARCHIVE_START <= date <= day else None


def archived_reports(root: Path, day: dt.date) -> Iterator[tuple[PurePosixPath, str]]:
    if not (root / '.git').exists():
        return
    log = subprocess.check_output([
        'git', '-C', str(root), 'log', '--full-history', '--diff-filter=AM', '--format=commit %H',
        '--name-only', 'HEAD', '--', *REPORTS,
    ], encoding='utf-8')
    revisions = []
    commit = ''
    for line in log.splitlines():
        if line.startswith('commit '):
            commit = line[7:]
        elif line:
            name = PurePosixPath(line)
            if report_date(name, day):
                revisions.append((name, commit))
    if not revisions:
        return
    specs = ''.join(f'{commit}:{name.as_posix()}\n' for name, commit in revisions)
    blobs = subprocess.check_output(
        ['git', '-C', str(root), 'cat-file', '--batch'], input=specs.encode('ascii'),
    )
    offset = 0
    for name, _ in revisions:
        end = blobs.index(b'\n', offset)
        fields = blobs[offset:end].split()
        if len(fields) != 3 or fields[1] != b'blob':
            raise RuntimeError(f'Cannot recover public Radar report: {name}')
        offset = end + 1 + int(fields[2])
        yield name, blobs[end + 1:offset].decode('utf-8')
        offset += 1


def public_reports(root: Path, day: dt.date) -> Iterator[tuple[PurePosixPath, str]]:
    for folder in REPORTS:
        for file in sorted((root / folder).glob('*.md')):
            name = PurePosixPath(folder, file.name)
            if report_date(name, day) and not file.is_symlink():
                yield name, file.read_text(encoding='utf-8')
    yield from archived_reports(root, day)


def archive_events(root: Path, day: dt.date) -> list[Event]:
    events = merge_occurrences(item for name, markdown in public_reports(root, day)
                               for item in parse_occurrences(markdown, name.stem, REPORTS[name.parts[0]]))
    weekly = build_reader_graph(root, day, events)
    by_id = {event.id: event for event in events}
    for topic in weekly['topics']:
        for child in topic['children']:
            for record in child['content']:
                data = {key: value for key, value in record.items() if key != 'date'}
                event = by_id.setdefault(record['id'], Event(**data))
                event.urls = list(dict.fromkeys(event.urls + record['urls']))
                event.kinds = sorted(set(event.kinds) | {'weekly'})
                event.first_seen = min(event.first_seen, record['first_seen'])
                event.last_seen = max(event.last_seen, record['last_seen'])
                event.published = event.published or record['published']
                event.summary = event.summary or record['summary']
                event.observed_on = sorted(set(event.observed_on) | set(record['observed_on']))
                path = (topic['label'], child['label'])
                if path not in event.topic_paths:
                    event.topic_paths.append(path)
    return list(by_id.values())


def build_database(root: Path, day: dt.date, output: Path) -> None:
    events = archive_events(root, day)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix='.sqlite3', delete=False) as pending:
        staging = Path(pending.name)
    try:
        with closing(sqlite3.connect(staging)) as db, db:
            db.execute('PRAGMA foreign_keys = ON')
            db.executescript(SCHEMA)
            db.executemany('INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)', (
                (row.id, row.title, row.summary, row.published, row.first_seen, row.last_seen) for row in events
            ))
            db.executemany('INSERT INTO sources VALUES (?, ?, ?, ?)', (
                (row.id, url, urlsplit(url).hostname, index)
                for row in events for index, url in enumerate(dict.fromkeys(row.urls))
            ))
            db.executemany('INSERT INTO observations VALUES (?, ?)', (
                (row.id, date) for row in events for date in (row.observed_on or [row.last_seen])
            ))
            db.executemany('INSERT INTO event_kinds VALUES (?, ?)', (
                (row.id, kind) for row in events for kind in row.kinds
            ))
            db.executemany('INSERT INTO event_topics VALUES (?, ?, ?)', (
                (row.id, *path) for row in events for path in row.topic_paths
            ))
        staging.replace(output)
    finally:
        staging.unlink(missing_ok=True)
