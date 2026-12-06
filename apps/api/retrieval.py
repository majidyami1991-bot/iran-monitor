"""Lexical retrieval for the local assistant (PostgreSQL only).

The query is built by this module from a fixed SQL shape; user input only
ever reaches the database as bound parameters (tokens, dates, ids). No SQL is
ever produced by the model. LIKE wildcards in user tokens are escaped.

Scoring (deterministic):
  title / Persian title hit  3 per token
  Persian summary hit        2 per token
  summary / topic / source   1 per token
  + trigram word_similarity of the whole question to the title (0..2)
  + small recency and importance terms
When the question has no searchable token (e.g. «مهم‌ترین اخبار امروز») or
nothing matches, the most important recent records in the window are used.

Results are de-duplicated by canonical URL and by event (one record per
event), capped at RESULT_LIMIT records, EXCERPT_CHARS per record and
CONTEXT_CHARS in total.
"""
import re
import time
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row

RESULT_LIMIT = 8
EXCERPT_CHARS = 700
CONTEXT_CHARS = 5500
CACHE_TTL = 120.0
_CACHE: dict = {}

_FA_NORM = str.maketrans({'ي': 'ی', 'ك': 'ک', 'ۀ': 'ه', 'ة': 'ه', 'ؤ': 'و', 'إ': 'ا', 'أ': 'ا', '٠': '0', '١': '1',
                          '٢': '2', '٣': '3', '٤': '4', '٥': '5', '٦': '6', '٧': '7', '٨': '8', '٩': '9',
                          '۰': '0', '۱': '1', '۲': '2', '۳': '3', '۴': '4', '۵': '5', '۶': '6', '۷': '7', '۸': '8', '۹': '9'})
STOP = frozenset('''
از به با در که را این آن برای یا و تا هم چه چی چگونه کدام کدامیک آیا است هست بود شد شده می نمی های ها ای
یک دو درباره مورد چیست کجا کی چرا بگو بده لطفا لطفاً اخبار خبر خبرها خبری منابع منبع روایت روند اطلاعات موجود
کافی شواهد ادعا ترین تر اتفاق اتفاقاتی افتاده افتاد منتشر شده‌اند نوشته‌اند نوشته مهم مهمترین مهم‌ترین امروز دیروز گذشته
ساعت روز هفته ماه اخیر جدید تفاوت چگونه بوده دارد دارند کرده کردند گزارش سامانه
the a an of to in on for and or is are was were be been what which who how why when where about any some
news latest today yesterday last past week month hours hour day days report reports source sources tell me please
did does do happened happen there their with from by this that these those than then into over under
'''.split())


def normalize(text):
    t = (text or '').translate(_FA_NORM).replace('‌', ' ')
    t = re.sub(r'[،؛؟٪-٭۔«»]', ' ', t)  # Persian punctuation
    return re.sub(r'\s+', ' ', t).strip()


def tokens(question):
    words = re.findall(r'[A-Za-z][A-Za-z0-9\-]{1,}|[0-9]{2,}|[؀-ۿ]{2,}', normalize(question).lower())
    out = []
    for w in words:
        if w in STOP or len(w) < 2:
            continue
        if w not in out:
            out.append(w)
    return out[:8]


def detect_window(question, now=None):
    """(start, label) from phrases in the question; None when absent."""
    q = normalize(question).lower()
    now = now or datetime.now(timezone.utc)
    if re.search(r'امروز|today', q):
        return now - timedelta(hours=24), '24h'
    if re.search(r'(24|۲۴)\s*ساعت|24\s*hours?|دیروز|yesterday', q):
        return now - timedelta(hours=48 if 'دیروز' in q or 'yesterday' in q else 24), '24h'
    if re.search(r'هفته|week', q):
        return now - timedelta(days=7), '7d'
    if re.search(r'ماه|month', q):
        return now - timedelta(days=30), '30d'
    return None, None


WINDOWS = {'24h': timedelta(hours=24), '7d': timedelta(days=7), '30d': timedelta(days=30)}


def _like(tok):
    return '%' + tok.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def _hit(col, weight):
    return (f"(SELECT count(*) FROM unnest(%(likes)s::text[]) AS lk WHERE {col} ILIKE lk ESCAPE '\\') * {weight}")


NEWS_SQL = '''
SELECT 'news' AS type, n.item_id AS record_id, n.title, n.summary AS summary,
  CASE WHEN tt.status='available' AND tt.review_status IS DISTINCT FROM 'needs_review' THEN tt.text END AS title_fa,
  CASE WHEN ts.status='available' AND ts.review_status IS DISTINCT FROM 'needs_review' THEN ts.text END AS summary_fa,
  n.canonical_url, COALESCE(n.published_at, n.fetched_at, n.collected_at) AS published_at,
  COALESCE(NULLIF(s.display_name, ''), s.hostname) AS source_name, n.source_id, a.category_id, a.category_label,
  ev.event_id,
  ({title_hit} + {title_fa_hit} + {sum_fa_hit} + {sum_hit} + {meta_hit}) AS hits,
  GREATEST(word_similarity(%(q)s, n.title), word_similarity(%(q)s, COALESCE(tt.text, ''))) AS sim
FROM news_items n
JOIN sources s ON s.source_id = n.source_id
LEFT JOIN item_topic_assignments a ON a.item_id = n.item_id AND a.taxonomy_version = %(taxv)s
LEFT JOIN news_item_translations tt ON tt.item_id=n.item_id AND tt.field='title' AND tt.target_language='fa'
LEFT JOIN news_item_translations ts ON ts.item_id=n.item_id AND ts.field='summary' AND ts.target_language='fa'
LEFT JOIN LATERAL (SELECT em.event_id FROM news_event_members em JOIN news_events e USING (event_id)
  WHERE em.item_id = n.item_id AND NOT em.manually_removed ORDER BY e.source_count DESC LIMIT 1) ev ON TRUE
WHERE COALESCE(n.published_at, n.fetched_at, n.collected_at) >= %(since)s
  AND (%(source)s::text IS NULL OR n.source_id = %(source)s)
  AND (%(topic)s::text IS NULL OR a.category_id = %(topic)s)
'''.format(title_hit=_hit('n.title', 3), title_fa_hit=_hit("COALESCE(tt.text, '')", 3),
           sum_fa_hit=_hit("COALESCE(ts.text, '')", 2),
           sum_hit=_hit("COALESCE(n.summary, '')", 1),
           meta_hit=_hit("COALESCE(a.category_label, '') || ' ' || COALESCE(s.display_name, s.hostname, '')", 1))

X_SQL = '''
SELECT 'x' AS type, p.post_id AS record_id, ('@' || p.author_handle) AS title, p.original_text AS summary,
  NULL::text AS title_fa, CASE WHEN t.status='available' THEN t.translated_text END AS summary_fa,
  p.post_url AS canonical_url, COALESCE(p.published_at, p.manually_registered_at) AS published_at,
  ('X · @' || p.author_handle) AS source_name, p.source_id, p.topic_id AS category_id, NULL::text AS category_label,
  p.event_id,
  ({text_hit} + {tr_hit} + {handle_hit}) AS hits,
  word_similarity(%(q)s, COALESCE(p.original_text, '')) AS sim
FROM x_posts p
LEFT JOIN x_post_translations t ON t.x_post_id = p.post_id AND t.target_language='fa'
WHERE coalesce(btrim(p.original_text), '') <> '' AND p.availability_status <> 'withdrawn'
  AND COALESCE(p.published_at, p.manually_registered_at) >= %(since)s
  AND (%(source)s::text IS NULL OR p.source_id = %(source)s)
  AND (%(topic)s::text IS NULL OR p.topic_id = %(topic)s)
'''.format(text_hit=_hit('p.original_text', 2), tr_hit=_hit("COALESCE(t.translated_text, '')", 3),
           handle_hit=_hit('p.author_handle', 2))


def _excerpt(r, use_translations=True):
    """Persian when a validated translation exists (and allowed), the original
    otherwise. The extractive assistant passes use_translations=False: a stored
    machine translation is never evidence for a verbatim quote."""
    title = (r['title_fa'] if use_translations else None) or r['title'] or ''
    body = (r['summary_fa'] if use_translations else None) or r['summary'] or ''
    lang = 'fa' if use_translations and (r['title_fa'] or r['summary_fa']) else 'original'
    text = normalize(body)[:EXCERPT_CHARS]
    if len(normalize(body)) > EXCERPT_CHARS:
        text = text.rsplit(' ', 1)[0] + ' …'
    return title.strip(), text, lang


V13_SQL = '''
SELECT 'news' AS type, n.item_id AS record_id, n.title, n.summary AS summary,
  n.canonical_url, COALESCE(n.published_at, n.fetched_at, n.collected_at) AS published_at,
  COALESCE(NULLIF(s.display_name, ''), s.hostname) AS source_name, n.source_id, ev.event_id
FROM news_items n
JOIN sources s ON s.source_id = n.source_id
LEFT JOIN LATERAL (SELECT em.event_id FROM news_event_members em JOIN news_events e USING (event_id)
  WHERE em.item_id = n.item_id AND NOT em.manually_removed ORDER BY e.source_count DESC, e.event_id LIMIT 1) ev ON TRUE
WHERE COALESCE(n.published_at, n.fetched_at, n.collected_at) >= %(since)s
'''


def _literal_hints(anchor):
    """Plain substrings for a coarse SQL prefilter (ILIKE). None when any
    pattern of the anchor has no literal of ≥ 3 characters: the anchor is then
    checked only by the exact Python regex (never a false negative)."""
    import assistant_relevance as ar
    if anchor.kind in ('code',):
        c = anchor.canonical
        return sorted({c, c.replace('-', ''), c.replace('-', ' ')})
    entry = next((e for e in ar.ENTITIES if e[0] == anchor.canonical), None)
    if entry is None:
        return [anchor.canonical] if len(anchor.canonical) >= 3 else None
    hints = []
    for p in entry[3]:
        lit = re.match(r'[A-Za-z0-9 /\-]+', p.replace('\\.', '.').replace('\\-', '-').replace('(?:', '').replace('(?i:', ''))
        if not lit or len(lit.group(0).strip()) < 3:
            return None
        hints.append(lit.group(0).strip())
    return hints


def code_title_counts(dsn, codes):
    """{code: number of news titles in the whole corpus that contain it as a
    token} — the rarity measure of relevance gate v1.1.0 (assistant v1.3.2).
    Read-only; every value is a bound parameter."""
    codes = sorted({c for c in codes if c and len(c) <= 16})[:40]
    if not codes:
        return {}
    out = {}
    with psycopg.connect(dsn) as c:
        c.execute('SET TRANSACTION READ ONLY')
        for code in codes:
            rx = '(^|[^A-Za-z0-9])' + re.escape(code).replace('\\-', '-?') + '($|[^A-Za-z0-9])'
            out[code] = c.execute('SELECT count(*) FROM news_items WHERE title ~ %s', (rx,)).fetchone()[0]
    return out


def search_v13(dsn, plan, *, now=None, limit=200):
    """Candidate records for the v1.3 extractive assistant: original text
    only (stored machine translations are never evidence), no dedup by event
    (the relevance gate and same-event verifier decide), dedup by URL only.
    Read-only; every value is a bound parameter."""
    now = now or datetime.now(timezone.utc)
    since = plan.since or datetime(2000, 1, 1, tzinfo=timezone.utc)
    args, where = {'since': since, 'lim': limit}, []
    if plan.intent == 'specific_record':
        where.append('(' + ' OR '.join(f'n.item_id LIKE %(rid{i})s' for i in range(len(plan.record_ids))) + ')')
        args.update({f'rid{i}': rid + '%' for i, rid in enumerate(plan.record_ids)})
    elif not plan.anchors and not plan.event_types:
        where.append('''n.item_id IN (SELECT em.item_id FROM news_event_members em JOIN news_events e USING (event_id)
            WHERE e.source_count >= 2 AND NOT em.manually_removed)''')
    else:
        for i, a in enumerate(plan.anchors):
            hints = _literal_hints(a)
            if hints:
                where.append(f"(n.title || ' ' || COALESCE(n.summary, '')) ILIKE ANY(%(h{i})s)")
                args[f'h{i}'] = [_like(h) for h in hints]
    sql = V13_SQL + ''.join(' AND ' + w for w in where) + ' ORDER BY published_at DESC NULLS LAST, record_id LIMIT %(lim)s'
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        c.execute('SET TRANSACTION READ ONLY')
        rows = c.execute(sql, args).fetchall()
    records, seen = [], set()
    for r in rows:
        url = (r['canonical_url'] or '').rstrip('/').lower()
        if url and url in seen:
            continue
        seen.add(url)
        title, text, _ = _excerpt({**r, 'title_fa': None, 'summary_fa': None}, use_translations=False)
        records.append({
            'evidence_id': f'R{len(records) + 1}', 'type': 'news', 'record_id': r['record_id'], 'title': title,
            'title_original': r['title'], 'excerpt': text, 'excerpt_language': 'original',
            'source_name': r['source_name'], 'source_id': r['source_id'],
            'published_at': r['published_at'].isoformat() if r['published_at'] else None,
            'canonical_url': r['canonical_url'], 'event_id': r['event_id'], 'internal_url': f"/news/{r['record_id']}"})
    return {'records': records, 'mode': 'anchored_v13', 'window': plan.window or 'all', 'since': since.isoformat(),
            'context_chars': sum(len(r['title']) + len(r['excerpt']) for r in records)}


def search(dsn, question, *, window=None, source_id=None, topic=None, content_type='all', taxonomy_version='3.0.0',
           now=None, use_cache=True, use_translations=True):
    """Returns {'records': [...], 'mode': 'keyword'|'recent', 'tokens': [...], 'window': label, 'context_chars': n}."""
    now = now or datetime.now(timezone.utc)
    q = normalize(question)[:500]
    toks = tokens(q)
    detected_since, detected_label = detect_window(q, now)
    if window in WINDOWS:
        since, label = now - WINDOWS[window], window
    elif window == 'all':
        since, label = datetime(2000, 1, 1, tzinfo=timezone.utc), 'all'
    elif detected_since:
        since, label = detected_since, detected_label
    else:
        since, label = now - timedelta(days=30), '30d'
    key = (q.lower(), label, source_id, topic, content_type, int(since.timestamp() // 60), use_translations)
    if use_cache and key in _CACHE and time.monotonic() - _CACHE[key][0] < CACHE_TTL:
        out = dict(_CACHE[key][1])
        out['cache_hit'] = True
        return out

    args = {'likes': [_like(t) for t in toks] or ['\x00never\x00'], 'q': q, 'since': since,
            'source': source_id or None, 'topic': topic or None, 'taxv': taxonomy_version}
    parts = []
    if content_type in ('all', 'news'):
        parts.append(NEWS_SQL)
    if content_type in ('all', 'x'):
        parts.append(X_SQL)
    sql = ' UNION ALL '.join(f'({p})' for p in parts)
    order = '''ORDER BY (hits + 2 * sim) DESC, published_at DESC NULLS LAST, record_id LIMIT 60'''
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        rows = c.execute(f'SELECT * FROM ({sql}) r WHERE hits > 0 OR sim > 0.45 {order}', args).fetchall()
        mode = 'keyword'
        if not rows:
            mode = 'recent'
            rows = c.execute(f'''SELECT * FROM ({sql}) r ORDER BY
                (CASE WHEN category_id IN ('security_defense','regional_geopolitics') THEN 1 ELSE 0 END) DESC,
                published_at DESC NULLS LAST, record_id LIMIT 60''', args).fetchall()

    records, seen_url, seen_event, total = [], set(), set(), 0
    for r in rows:
        url = (r['canonical_url'] or '').rstrip('/').lower()
        if url and url in seen_url:
            continue
        if r['event_id'] and r['event_id'] in seen_event:
            continue
        title, text, lang = _excerpt(r, use_translations)
        size = len(title) + len(text)
        if total + size > CONTEXT_CHARS:
            if records:
                break
            text = text[:max(0, CONTEXT_CHARS - len(title))]
            size = len(title) + len(text)
        seen_url.add(url)
        if r['event_id']:
            seen_event.add(r['event_id'])
        total += size
        records.append({
            'evidence_id': f'E{len(records) + 1}', 'type': r['type'], 'record_id': r['record_id'],
            'title': title, 'title_original': r['title'], 'excerpt': text, 'excerpt_language': lang,
            'source_name': r['source_name'], 'source_id': r['source_id'],
            'published_at': r['published_at'].isoformat() if r['published_at'] else None,
            'canonical_url': r['canonical_url'], 'category_id': r['category_id'], 'category_label': r['category_label'],
            'event_id': r['event_id'],
            'internal_url': (f"/news/{r['record_id']}" if r['type'] == 'news' else f"/social/posts/{r['record_id']}"),
        })
        if len(records) >= RESULT_LIMIT:
            break
    out = {'records': records, 'mode': mode, 'tokens': toks, 'window': label, 'context_chars': total, 'cache_hit': False}
    if use_cache:
        _CACHE[key] = (time.monotonic(), out)
        if len(_CACHE) > 256:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:64]:
                _CACHE.pop(k, None)
    return out


def search_stage_a(dsn, plan, *, taxonomy_version: str = '3.0.0', limit: int = 10):
    """Stage A: Bounded, read-only candidate search over titles, summaries, topics,
    translations, events, and source metadata."""
    terms = []
    seen_t = set()
    for grp in (plan.get('entities') or [], plan.get('keywords') or [], plan.get('synonyms') or []):
        for t in grp:
            s = normalize(t).lower()
            if len(s) >= 2 and s not in seen_t:
                seen_t.add(s)
                terms.append(s)
            if len(terms) >= 16:
                break
        if len(terms) >= 16:
            break

    likes = [_like(t) for t in terms] or ['\x00never\x00']
    src_names = [normalize(s).lower() for s in (plan.get('source_names') or []) if normalize(s)]
    src_likes = [_like(s) for s in src_names]

    where = []
    args: dict = {
        'likes': likes,
        'q': ' '.join(terms[:8]) or '',
        'taxv': taxonomy_version,
        'lim': min(max(int(limit), 1), 20),
    }

    if plan.get('date_from'):
        where.append('COALESCE(n.published_at, n.fetched_at, n.collected_at) >= %(d_from)s::date')
        args['d_from'] = plan['date_from']
    if plan.get('date_to'):
        where.append("COALESCE(n.published_at, n.fetched_at, n.collected_at) < (%(d_to)s::date + interval '1 day')")
        args['d_to'] = plan['date_to']
    if src_likes:
        where.append("(COALESCE(s.display_name,'') || ' ' || COALESCE(s.hostname,'') || ' ' || COALESCE(s.name,'')) ILIKE ANY(%(src_likes)s)")
        args['src_likes'] = src_likes

    hits_expr = (
        _hit('n.title', 3) + ' + '
        + _hit("COALESCE(tt.text, '')", 3) + ' + '
        + _hit("COALESCE(ts.text, '')", 2) + ' + '
        + _hit("COALESCE(n.summary, '')", 2) + ' + '
        + _hit("COALESCE(ic.category_label, '') || ' ' || COALESCE(s.display_name, s.hostname, '') || ' ' || COALESCE(tstr.topics_str, '')", 1)
    )
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    base_sql = f'''
        SELECT n.item_id AS record_id, n.title, n.summary, n.canonical_url,
               COALESCE(n.published_at, n.fetched_at, n.collected_at) AS published_at,
               COALESCE(NULLIF(s.display_name, ''), s.hostname) AS source_name,
               n.source_id, ic.category_id, ic.category_label, ev.event_id,
               ({hits_expr}) AS hits
        FROM news_items n
        JOIN sources s ON s.source_id = n.source_id
        LEFT JOIN item_classifications ic ON ic.item_id = n.item_id
        LEFT JOIN news_item_translations tt ON tt.item_id = n.item_id AND tt.field = 'title' AND tt.target_language = 'fa'
        LEFT JOIN news_item_translations ts ON ts.item_id = n.item_id AND ts.field = 'summary' AND ts.target_language = 'fa'
        LEFT JOIN LATERAL (
            SELECT string_agg(nt.topic, ' ') AS topics_str FROM news_item_topics nt WHERE nt.item_id = n.item_id
        ) tstr ON TRUE
        LEFT JOIN LATERAL (
            SELECT em.event_id FROM news_event_members em JOIN news_events e USING(event_id)
            WHERE em.item_id = n.item_id AND NOT em.manually_removed ORDER BY e.source_count DESC LIMIT 1
        ) ev ON TRUE
        {where_sql}
    '''

    with psycopg.connect(dsn, row_factory=dict_row) as c:
        c.execute('SET TRANSACTION READ ONLY')
        if terms:
            rows = c.execute(f'SELECT * FROM ({base_sql}) q WHERE hits > 0 ORDER BY hits DESC, published_at DESC NULLS LAST, record_id LIMIT %(lim)s', args).fetchall()
        else:
            rows = []
        # For explicit source/date listing requests with no keywords, return most recent matching records
        if not rows and (src_likes or plan.get('date_from') or plan.get('intent') == 'list_records'):
            rows = c.execute(f'SELECT * FROM ({base_sql}) q ORDER BY published_at DESC NULLS LAST, record_id LIMIT %(lim)s', args).fetchall()

    candidates, seen_url = [], set()
    for r in rows:
        url = (r['canonical_url'] or '').rstrip('/').lower()
        if url and url in seen_url:
            continue
        if url:
            seen_url.add(url)
        candidates.append({
            'evidence_id': f'E{len(candidates) + 1}',
            'type': 'news',
            'record_id': r['record_id'],
            'title': (r['title'] or '').strip(),
            'title_original': (r['title'] or '').strip(),
            'summary': (r['summary'] or '').strip(),
            'excerpt': (r['summary'] or '').strip()[:EXCERPT_CHARS],
            'source_name': r['source_name'],
            'source_id': r['source_id'],
            'published_at': r['published_at'].isoformat() if r['published_at'] else None,
            'canonical_url': r['canonical_url'],
            'category_id': r['category_id'],
            'category_label': r['category_label'],
            'event_id': r['event_id'],
            'internal_url': f"/news/{r['record_id']}",
        })
    return candidates


def fetch_stage_b_passages(dsn, candidates, search_terms, *, max_per_item=3, max_item_chars=1200, max_total_chars=6500):
    """Stage B: Retrieve full article bodies only for Stage A candidates and extract relevant passages."""
    if not candidates:
        return candidates
    ids = [c['record_id'] for c in candidates]
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        c.execute('SET TRANSACTION READ ONLY')
        rows = c.execute('''
            SELECT item_id, original_text, extraction_status
            FROM news_item_content
            WHERE item_id = ANY(%s) AND extraction_status = 'available' AND COALESCE(btrim(original_text), '') <> ''
        ''', (ids,)).fetchall()
    bodies = {r['item_id']: r['original_text'] for r in rows}
    terms_low = [t.lower() for t in (search_terms or []) if t and len(t) >= 2]

    total_chars = 0
    for cand in candidates:
        body = bodies.get(cand['record_id'])
        if not body:
            text = (cand.get('summary') or cand.get('title') or '')[:max_item_chars]
        else:
            paras = [p.strip() for p in re.split(r'\n+', body) if len(p.strip()) >= 25]
            if not paras:
                text = body.strip()[:max_item_chars]
            else:
                scored = []
                for idx, p in enumerate(paras):
                    p_low = p.lower()
                    score = sum(1 for t in terms_low if t in p_low)
                    scored.append((score, -idx, idx, p))
                scored.sort(reverse=True)
                chosen_idx = sorted({x[2] for x in scored[:max_per_item]} | {0})
                parts = []
                cur_len = 0
                for idx in chosen_idx:
                    p = paras[idx]
                    if cur_len + len(p) + 2 > max_item_chars and parts:
                        break
                    parts.append(p[:max_item_chars - cur_len] if not parts else p)
                    cur_len += len(parts[-1]) + 2
                text = '\n'.join(parts)

        remaining = max_total_chars - total_chars
        if remaining <= 120:
            cand['excerpt'] = (cand.get('summary') or cand.get('title') or '')[:200]
        else:
            cand['excerpt'] = text[:min(len(text), remaining)]
            total_chars += len(cand['excerpt'])
    return candidates
