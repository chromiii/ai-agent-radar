import datetime as dt
import json
import sqlite3
import subprocess

from radar import render_ai_daily_markdown, validate_daily_classification
from radar_reader import render_reader


DAY = dt.date(2026, 11, 29)


def report(root, folder, date, text):
    path = root / folder / f'{date}.md'
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def git(root, *args):
    subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)


def reader_data(html):
    return json.loads(html.split('id="feed-data" type="application/json">', 1)[1].split('</script>', 1)[0])


def test_daily_model_adds_grounded_graph_paths_without_replacing_weekly(tmp_path):
    item = {'id': 'item_1', 'title': 'Browser Agent Audit', 'url': 'https://example.org/audit',
            'source': 'arxiv', 'summary': 'Evidence ' * 30}
    model = {'must_read': ['item_1'], 'skip': ['item_2'], 'topics': {
        'item_1': ['浏览器代理', '轨迹验证'], 'item_2': ['未选中的资料', '不发布'],
        'fake': ['虚构', '条目'],
    }}
    curated = validate_daily_classification(model, [item, {'id': 'item_2'}])
    assert curated['topics'] == {'item_1': ['浏览器代理', '轨迹验证']}
    report(tmp_path, 'inbox', DAY, render_ai_daily_markdown(DAY, [item], curated))
    report(tmp_path, 'company', DAY, '### Company report\n- Link: https://example.org/company\n')
    report(tmp_path, 'inbox', '2026-11-30', '### Future\n- Link: https://example.org/future\n')
    state = tmp_path / 'state'
    state.mkdir()
    (state / 'trending_terms.json').write_text(json.dumps({
        'generated_at': '2026-11-28', 'curated': {'topic_graph': [{
            'label': '每周独立主题', 'children': [{'label': '长期趋势', 'sources': [
                {'title': 'Weekly paper', 'url': 'https://example.org/weekly'},
            ]}],
        }]},
    }), encoding='utf-8')
    graph = reader_data(render_reader(tmp_path, DAY))['graph']
    assert graph['daily_at'] == '2026-11-29' and graph['generated_at'] == '2026-11-28'
    assert [topic['label'] for topic in graph['topics']] == ['浏览器代理', '公司动态', '每周独立主题']
    [child] = graph['topics'][0]['children']
    assert child['label'] == '轨迹验证'
    assert child['content'][0]['urls'] == ['https://example.org/audit']


def test_sqlite_keeps_public_prior_reports_after_weekly_pruning(tmp_path):
    from radar_database import build_database

    git(tmp_path, 'init')
    old = report(tmp_path, 'inbox', '2026-11-14', '### Removed before launch\n- Link: https://old.example/outside\n')
    kept = report(tmp_path, 'inbox', '2026-11-15',
                  '### Archived paper\n- Link: https://arxiv.org/abs/2611.12345\n- 图谱主题：代理评测 / 轨迹验证\n')
    (tmp_path / '.env').write_text('Private value excluded', encoding='utf-8')
    active = report(tmp_path, 'inbox', DAY,
                    '### First run only\n- Link: https://example.org/first-run\n')
    git(tmp_path, 'add', '.')
    git(tmp_path, '-c', 'user.name=Radar test', '-c', 'user.email=test@example.org', 'commit', '-m', 'Initial reports')
    old.unlink()
    kept.unlink()
    report(tmp_path, 'inbox', DAY, '### Archived paper\n- Link: https://huggingface.co/papers/2611.12345\n')
    report(tmp_path, 'company', DAY, '### New company release\n- Link: https://example.org/release\n')
    report(tmp_path, 'inbox', '2026-11-30', '### Future result\n- Link: https://example.org/future\n')
    git(tmp_path, 'add', '.')
    git(tmp_path, '-c', 'user.name=Radar test', '-c', 'user.email=test@example.org', 'commit', '-m', 'Prune and replace')
    path = tmp_path / 'radar.sqlite3'
    build_database(tmp_path, DAY, path)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert db.execute('SELECT title, first_seen FROM events ORDER BY title').fetchall() == [
            ('Archived paper', '2026-11-15'), ('First run only', '2026-11-29'), ('New company release', '2026-11-29'),
        ]
        assert db.execute('SELECT topic, subtopic FROM event_topics').fetchall() == [('代理评测', '轨迹验证')]
        assert db.execute('SELECT COUNT(*) FROM sources WHERE domain IN (?, ?)',
                          ('arxiv.org', 'huggingface.co')).fetchone() == (2,)
        assert db.execute('SELECT observed_on FROM observations WHERE event_id = '
                          "(SELECT id FROM events WHERE title = 'Archived paper') ORDER BY observed_on").fetchall() == [
            ('2026-11-15',), ('2026-11-29',),
        ]
    assert active.exists() and not kept.exists()
    assert b'Private value excluded' not in path.read_bytes()


def test_latest_daily_matches_its_own_collection_date(tmp_path):
    shared = '### Shared evidence\n- Link: https://example.org/shared\n'
    report(tmp_path, 'inbox', '2026-11-28', shared +
           '### Daily-specific paper\n- Link: https://example.org/research\n- 图谱主题：代理评测 / 多轮验证\n')
    report(tmp_path, 'company', DAY, shared)
    graph = reader_data(render_reader(tmp_path, DAY))['graph']
    assert graph['daily_at'] == DAY.isoformat()
    by_topic = {topic['label']: topic for topic in graph['topics']}
    assert by_topic['代理评测']['children'][0]['content'][0]['title'] == 'Daily-specific paper'


def test_sqlite_preserves_weekly_observation_for_a_daily_source(tmp_path):
    from radar_database import build_database

    report(tmp_path, 'inbox', DAY, '### Same evidence\n- Link: https://example.org/shared\n')
    state = tmp_path / 'state'
    state.mkdir()
    (state / 'trending_terms.json').write_text(json.dumps({
        'generated_at': '2026-11-28', 'curated': {'topic_graph': [{
            'label': '长期主题', 'children': [{'label': '长期词条', 'sources': [{
                'title': 'Same evidence', 'url': 'https://example.org/shared', 'published': '2026-11-20',
            }]}],
        }]},
    }), encoding='utf-8')
    path = tmp_path / 'radar.sqlite3'
    build_database(tmp_path, DAY, path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT published, first_seen, last_seen FROM events').fetchall() == [
            ('2026-11-20', '2026-11-28', '2026-11-29'),
        ]
        assert db.execute('SELECT observed_on FROM observations ORDER BY observed_on').fetchall() == [
            ('2026-11-28',), ('2026-11-29',),
        ]
