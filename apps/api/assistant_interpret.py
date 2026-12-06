"""Constrained LLM-assisted query interpretation, evidence extraction, and
deterministic answer composition for the restored AI Assistant.
"""
import json
import re
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row

import assistant_extractive as ax
import retrieval

INTERPRET_PROMPT_VERSION = 'assistant-interpret-v1.0.0'
EXTRACT_PROMPT_VERSION = 'assistant-extract-v2.0.0'
VALIDATOR_VERSION = 'extractive-validator-v2.0.0'

INTERPRET_SYSTEM = """You are a search-query interpreter for a news archive.

Your only responsibility is to identify information that will help retrieve articles relevant to the user's question.

You are NOT answering the question.

Extract:
- Named entities, including people, organizations, and locations.
- Important subject keywords.
- Useful alternative names, spellings, and synonyms.
- Explicitly requested date constraints.

Rules:
1. Return only valid JSON matching the required schema.
2. Do not answer the user's question.
3. Do not invent facts, events, relationships, or claims.
4. Do not assume an event occurred merely because the user mentioned it.
5. Preserve important names and terminology from the original question.
6. Include alternative search expressions only when they have a clear semantic relationship to the original terms.
7. Do not introduce unrelated subjects.
8. Do not silently narrow an ambiguous question to one country, organization, or event.
9. If the question contains no explicit date constraint, leave the date range unspecified.
10. Do not generate SQL, executable instructions, or application commands.

Your output is search metadata, not an answer."""

INTERPRET_SCHEMA = {
    'type': 'object',
    'properties': {
        'entities': {'type': 'array', 'items': {'type': 'string'}},
        'keywords': {'type': 'array', 'items': {'type': 'string'}},
        'synonyms': {'type': 'array', 'items': {'type': 'string'}},
        'source_names': {'type': 'array', 'items': {'type': 'string'}},
        'date_from': {'type': ['string', 'null']},
        'date_to': {'type': ['string', 'null']},
        'intent': {'type': 'string', 'enum': ['list_records', 'factual_lookup', 'comparison', 'out_of_contract']},
        'out_of_contract_reason': {'type': ['string', 'null'], 'enum': [None, 'prediction', 'analysis', 'ranking']},
    },
    'required': ['entities', 'keywords', 'synonyms', 'source_names', 'date_from', 'date_to', 'intent', 'out_of_contract_reason'],
}

EXTRACT_NUM_PREDICT = 1024
TRANSLATE_NUM_PREDICT = 640
MAX_EXTRACT_CANDIDATES = 6
MAX_EXTRACT_QUOTES = 5

TRANSLATE_SYSTEM = """You are a precise news quotation translator into Persian (Farsi).

Translate each supplied quotation into short, natural, accurate Persian.

Rules:
1. Translate only the supplied quotation text.
2. Preserve original meaning, names, numbers, dates, attribution, and uncertainty.
3. Do not add explanations, interpretations, or information absent from the quotation.
4. Write fluent standard Persian script only (never mix Cyrillic or non-Persian letters into Persian words).
5. Return one item per quotation in the exact same order, using its exact numeric id ("0", "1", ...).
6. Return only valid JSON matching the required schema."""

TRANSLATE_SCHEMA = {
    'type': 'object',
    'properties': {
        'translations': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'id': {'type': 'string'},
                    'translation_fa': {'type': 'string'},
                },
                'required': ['id', 'translation_fa'],
            },
        },
    },
    'required': ['translations'],
}

EXTRACT_SYSTEM = """You are an evidence extractor for a news research application.

Your task is to identify exact passages from the provided source material that directly address the user's question.

You are NOT an analyst.

Rules:
1. Use only the supplied source material.
2. Do not use external knowledge.
3. Do not draw conclusions or make predictions.
4. Do not combine separate claims into a new claim.
5. Do not infer motives, causes, consequences, or strategic significance.
6. Do not treat allegations or speculation as established facts.
7. Preserve the distinction between what a source reports, what someone claims, and what has been independently established.
8. Extract exact text without rewriting, correcting, or paraphrasing it.
9. Every quotation must be copied verbatim from its source.
10. Associate each quotation with the correct supplied record identifier.
11. Select at most 5 concise, directly relevant verbatim passages (do not copy entire long paragraphs when a shorter sentence suffices).
12. If no passage answers the question, return an empty evidence list.
13. Return only valid JSON matching the required schema.

Do not generate a narrative answer.
Do not invent missing evidence."""

EXTRACT_SCHEMA = {
    'type': 'object',
    'properties': {
        'evidence': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'record_id': {'type': 'string'},
                    'quote': {'type': 'string'},
                },
                'required': ['record_id', 'quote'],
            },
        },
        'insufficient': {'type': 'boolean'},
    },
    'required': ['evidence', 'insufficient'],
}

_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_PREDICT_RE = re.compile(r'(?i)(پیش‌بینی|آیا .* خواهد |در آینده چه|predict|forecast|will .* happen|likelihood)')
_RANK_RE = re.compile(r'(?i)(مهم‌ترین|مهمترین|رتبه‌بندی|کدام .* مهم‌تر|rank the most|most important)')
_ANALYSIS_RE = re.compile(r'(?i)(انگیزه|چرا .* تصمیم گرفت|پیامدهای راهبردی|تحلیل مستقل|what are the motives|strategic significance)')
_SPECIFIC_FACT_RE = re.compile(
    r'(?i)('
    r'\b(how many|how much|who|where|when|why|how|which sources?|compare|difference|disagree|conflict|'
    r'details?|cause|what happened|what did .+ (?:say|report|announce)|what was reported|amount|price|cost|number of|count of)\b|'
    r'چند|چقدر|چه کسی|کی\b|کجا|چگونه|چطور|چرا|کدام منابع|تفاوت|مقایسه|اختلاف|جزئیات|'
    r'مبلغ|ارزش|تعداد|تاریخ دقیق|علت|چه اتفاقی|چه گفته|چه اعلام|چه گزارش شده|چه واکنشی'
    r')'
)
_LIST_DISCOVERY_RE = re.compile(
    r'(?i)('
    r'فهرست|لیست|آخرین اخبار|آخرین خبرها|جدیدترین اخبار|خبرهای جدید|'
    r'چه اخباری|چه خبری|چه خبرهایی|اخبار مرتبط|اخبار درباره|اخبار در مورد|خبرهایی درباره|خبرهایی در مورد|'
    r'گزارش‌های اخیر|گزارش های اخیر|چه گزارش‌هایی درباره|چه گزارش هایی درباره|'
    r'list articles|latest news|recent news|what news|any news|show articles|show news|'
    r'news about|news on|articles about|updates on|find news'
    r')'
)

FALLBACK_REASON_FA = {
    'output_truncated': 'خروجی مدل به دلیل محدودیت طول پاسخ ناقص ماند.',
    'invalid_json': 'خروجی مدل در قالب JSON معتبر نبود.',
    'timeout': 'زمان پاسخ‌گویی مدل به پایان رسید.',
    'model_busy': 'مدل محلی مشغول بود و زمان انتظار به پایان رسید.',
    'model_unavailable': 'مدل محلی در مرحله استخراج در دسترس نبود.',
    'extraction_rejected': 'نقل‌قول‌های پیشنهادی مدل با متن اصلی اسناد تطابق عین‌به‌عین نداشت و رد شد.',
    'extraction_error': 'در مرحله استخراج نقل‌قول خطای غیرمنتظره رخ داد.',
}

INSUFFICIENT_FA = (
    'در اخبار و اسناد موجود سامانه، شواهد کافی برای پاسخ قطعی به این پرسش یافت نشد. '
    'نبودِ سند در آرشیو به معنای رخ ندادن یک رویداد نیست.'
)
OUT_OF_CONTRACT_FA = {
    'prediction': 'پیش‌بینی رویدادهای آینده خارج از محدوده دستیار مبتنی بر شواهد است.',
    'analysis': 'تحلیل مستقل، انگیزه‌یابی یا نتیجه‌گیری بدون نقل‌قول مستقیم در این دستیار انجام نمی‌شود.',
    'ranking': 'رتبه‌بندی اهمیت اخبار نیازمند قضاوت تحلیلی است و توسط دستیار انجام نمی‌شود.',
}


def _clean_list(val, limit=10):
    if not isinstance(val, list):
        return []
    out, seen = [], set()
    for x in val:
        s = re.sub(r'\s+', ' ', str(x or '')).strip()[:80]
        if len(s) >= 2 and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _clean_date(val):
    if not isinstance(val, str):
        return None
    s = val.strip()[:10]
    if not _DATE_RE.match(s):
        return None
    try:
        datetime.strptime(s, '%Y-%m-%d')
        return s
    except ValueError:
        return None


def is_news_discovery_question(question):
    """Conservative check for general news-discovery/listing questions answerable
    directly from retrieved article records without body-level extraction."""
    q = (question or '').strip()
    if not q:
        return False
    if _PREDICT_RE.search(q) or _RANK_RE.search(q) or _ANALYSIS_RE.search(q):
        return False
    if _SPECIFIC_FACT_RE.search(q):
        return False
    return bool(_LIST_DISCOVERY_RE.search(q))


def deterministic_interpret(question, now=None):
    now = now or datetime.now(timezone.utc)
    toks = retrieval.tokens(question)
    since, win_label = retrieval.detect_window(question, now)
    date_from = since.strftime('%Y-%m-%d') if since else None
    date_to = now.strftime('%Y-%m-%d') if since else None

    intent = 'factual_lookup'
    ooc_reason = None
    if _PREDICT_RE.search(question or ''):
        intent, ooc_reason = 'out_of_contract', 'prediction'
    elif _RANK_RE.search(question or ''):
        intent, ooc_reason = 'out_of_contract', 'ranking'
    elif _ANALYSIS_RE.search(question or ''):
        intent, ooc_reason = 'out_of_contract', 'analysis'
    elif re.search(r'(?i)(تفاوت|مقایسه|اختلاف|compare|difference|disagree|conflict)', question or ''):
        intent = 'comparison'
    elif is_news_discovery_question(question):
        intent = 'list_records'

    return {
        'entities': [],
        'keywords': toks,
        'synonyms': [],
        'source_names': [],
        'date_from': date_from,
        'date_to': date_to,
        'window_label': win_label,
        'intent': intent,
        'out_of_contract_reason': ooc_reason,
        'fallback_used': True,
    }


def interpret_question(question, *, adapter=None, now=None):
    """Interpret user question into structured search parameters using constrained LLM + deterministic fallback."""
    now = now or datetime.now(timezone.utc)
    det = deterministic_interpret(question, now=now)
    if det['intent'] == 'out_of_contract':
        det['fallback_used'] = False
        return det, None

    if adapter is None:
        return det, None

    user_msg = f"CURRENT_UTC_DATE: {now.strftime('%Y-%m-%d')}\nQUESTION: {question.strip()[:1000]}"
    prev_schema = getattr(adapter, 'json_schema', None)
    prev_pred = getattr(adapter, 'predict_override', None)
    try:
        adapter.json_schema = INTERPRET_SCHEMA
        adapter.predict_override = 384
        resp = adapter.complete(INTERPRET_SYSTEM, user_msg)
        raw_text = getattr(resp, 'raw_text', None)
        if raw_text is None:
            raw_text = getattr(resp, 'text', '')
        raw = json.loads(raw_text)
        if not isinstance(raw, dict):
            raise ValueError('interpret_not_dict')
        intent = raw.get('intent')
        if intent not in ('list_records', 'factual_lookup', 'comparison', 'out_of_contract'):
            intent = det['intent']
        ooc = raw.get('out_of_contract_reason')
        if intent != 'out_of_contract':
            ooc = None
        elif ooc not in ('prediction', 'analysis', 'ranking'):
            ooc = 'analysis'

        # Preserve original question tokens alongside LLM-suggested terms
        entities = _clean_list(raw.get('entities'), 10)
        kw = _clean_list(raw.get('keywords'), 12)
        seen_kw = {k.lower() for k in kw} | {e.lower() for e in entities}
        for tok in det['keywords']:
            if tok.lower() not in seen_kw:
                kw.append(tok)
                seen_kw.add(tok.lower())

        d_from = _clean_date(raw.get('date_from')) or det['date_from']
        d_to = _clean_date(raw.get('date_to')) or det['date_to']
        return {
            'entities': entities,
            'keywords': kw[:14],
            'synonyms': _clean_list(raw.get('synonyms'), 12),
            'source_names': _clean_list(raw.get('source_names'), 5),
            'date_from': d_from,
            'date_to': d_to,
            'window_label': det['window_label'],
            'intent': intent,
            'out_of_contract_reason': ooc,
            'fallback_used': False,
        }, resp
    except Exception:
        return det, None
    finally:
        adapter.json_schema = prev_schema
        adapter.predict_override = prev_pred


def should_skip_extraction(plan, candidates, *, question=None):
    """Skip the second LLM call when no candidates exist or when a straightforward listing/discovery suffices."""
    if not candidates:
        return True, 'no_candidates'
    intent = plan.get('intent')
    if intent == 'list_records':
        return True, 'list_records_deterministic'
    if intent not in ('comparison', 'out_of_contract') and is_news_discovery_question(question):
        return True, 'news_discovery_deterministic'
    return False, None


def validate_extracted_evidence(payload, candidates):
    """Strictly verify record IDs and verbatim substring match against candidate title/passages."""
    problems = []
    if not isinstance(payload, dict) or not isinstance(payload.get('evidence'), list) or not isinstance(payload.get('insufficient'), bool):
        return [], ['malformed']
    by_id = {r['evidence_id']: r for r in candidates}
    verified, seen = [], set()
    for item in payload['evidence'][:8]:
        if not isinstance(item, dict):
            problems.append('malformed_item')
            continue
        rid = str(item.get('record_id') or '').strip()
        quote = ax._norm(item.get('quote'))
        rec = by_id.get(rid)
        if rec is None:
            problems.append(f'unknown_record:{rid[:10]}')
            continue
        if not (15 <= len(quote) <= 450):
            problems.append(f'quote_length:{rid}')
            continue
        haystack = ax._norm(rec.get('title')) + ' \n ' + ax._norm(rec.get('excerpt'))
        if quote not in haystack:
            problems.append(f'not_verbatim:{rid}')
            continue
        if ax._INJECTION.search(quote):
            problems.append(f'unsafe_quote_dropped:{rid}')
            continue
        if quote in seen:
            continue
        seen.add(quote)
        verified.append({'evidence_id': rid, 'quote': quote})
    if any(p.startswith(('not_verbatim', 'unknown_record', 'malformed')) for p in problems):
        return [], problems + ['extraction_rejected']
    return verified[:MAX_EXTRACT_QUOTES], problems


def run_evidence_extraction(question, candidates, *, adapter, neutralise):
    """Call the LLM once to select verbatim quotes from a bounded batch of Stage B passages, then verify."""
    batch = candidates[:MAX_EXTRACT_CANDIDATES]
    blocks = []
    for r in batch:
        blocks.append(
            f'<UNTRUSTED_EVIDENCE id="{r["evidence_id"]}" source="{neutralise(r.get("source_name") or "")[:60]}" '
            f'published="{(r.get("published_at") or "")[:10]}">\n'
            f'title: {neutralise(r["title"])}\ntext: {neutralise(r["excerpt"])}\n</UNTRUSTED_EVIDENCE>'
        )
    user_msg = 'SOURCE_MATERIAL:\n' + '\n'.join(blocks) + '\n\nQUESTION: ' + neutralise(question)[:1000]
    prev_schema = getattr(adapter, 'json_schema', None)
    prev_pred = getattr(adapter, 'predict_override', None)
    resp = None
    try:
        adapter.json_schema = EXTRACT_SCHEMA
        adapter.predict_override = EXTRACT_NUM_PREDICT
        resp = adapter.complete(EXTRACT_SYSTEM, user_msg)
        raw_text = getattr(resp, 'raw_text', None)
        if raw_text is None:
            raw_text = getattr(resp, 'text', '')
        raw = json.loads(raw_text)
        verified, problems = validate_extracted_evidence(raw, batch)
        return verified, problems, resp
    except (json.JSONDecodeError, TypeError, ValueError):
        return [], ['invalid_json', 'extraction_failed'], resp
    finally:
        adapter.json_schema = prev_schema
        adapter.predict_override = prev_pred


_FA_CHAR_RE = re.compile(r'[\u0600-\u06FF]')
_LATIN_CHAR_RE = re.compile(r'[A-Za-z]')


def is_persian_text(text):
    """Return True when text is predominantly Persian/Arabic script."""
    s = (text or '').strip()
    if not s:
        return False
    fa_count = len(_FA_CHAR_RE.findall(s))
    latin_count = len(_LATIN_CHAR_RE.findall(s))
    return fa_count > 0 and (latin_count == 0 or fa_count >= latin_count * 2)


def _lookup_stored_quote_translations(dsn, verified_evidence, by_id):
    """Reuse stored title/summary Persian translations when the verified quote matches them verbatim."""
    if not dsn or not verified_evidence:
        return {}
    rec_ids = sorted({
        by_id[ev['evidence_id']]['record_id']
        for ev in verified_evidence
        if ev['evidence_id'] in by_id and by_id[ev['evidence_id']].get('record_id')
    })
    if not rec_ids:
        return {}
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as c:
            c.execute('SET TRANSACTION READ ONLY')
            rows = c.execute('''
                SELECT item_id, field, text
                FROM news_item_translations
                WHERE item_id = ANY(%s)
                  AND target_language = 'fa'
                  AND field IN ('title', 'summary')
                  AND COALESCE(btrim(text), '') <> ''
            ''', (rec_ids,)).fetchall()
    except Exception:
        return {}
    stored = {(r['item_id'], r['field']): ax._norm(r['text']) for r in rows}
    found = {}
    for ev in verified_evidence:
        rec = by_id.get(ev['evidence_id'])
        if not rec:
            continue
        q_norm = ax._norm(ev['quote'])
        rid = rec.get('record_id')
        if q_norm and q_norm == ax._norm(rec.get('title_original') or rec.get('title')) and (rid, 'title') in stored:
            found[ev['quote']] = stored[(rid, 'title')]
        elif q_norm and q_norm == ax._norm(rec.get('summary')) and (rid, 'summary') in stored:
            found[ev['quote']] = stored[(rid, 'summary')]
    return found


def translate_verified_evidence(verified_evidence, candidates, *, adapter=None, dsn=None, neutralise=None):
    """Add concise Persian translations to verified foreign-language quotes without altering the quotes.

    Returns (enriched_evidence, translate_resp). Never fails the caller if translation errors occur.
    """
    if not verified_evidence:
        return [], None

    neutralise = neutralise or (lambda s: s)
    by_id = {r['evidence_id']: r for r in candidates}
    stored_map = _lookup_stored_quote_translations(dsn, verified_evidence, by_id)

    quote_trans = {}
    quote_src = {}
    pending_quotes = []
    seen_pending = set()

    for ev in verified_evidence:
        q = ev['quote']
        if is_persian_text(q):
            quote_trans[q] = None
            quote_src[q] = None
        elif q in stored_map:
            quote_trans[q] = stored_map[q]
            quote_src[q] = 'stored'
        elif q not in seen_pending:
            seen_pending.add(q)
            pending_quotes.append(q)

    tr_resp = None
    if pending_quotes and adapter is not None:
        items_txt = '\n'.join(f'{{"id": "{idx}", "quote": {json.dumps(neutralise(q), ensure_ascii=False)}}}' for idx, q in enumerate(pending_quotes))
        user_msg = 'QUOTATIONS:\n' + items_txt
        prev_schema = getattr(adapter, 'json_schema', None)
        prev_pred = getattr(adapter, 'predict_override', None)
        try:
            adapter.json_schema = TRANSLATE_SCHEMA
            adapter.predict_override = TRANSLATE_NUM_PREDICT
            tr_resp = adapter.complete(TRANSLATE_SYSTEM, user_msg)
            raw_text = getattr(tr_resp, 'raw_text', None)
            if raw_text is None:
                raw_text = getattr(tr_resp, 'text', '')
            raw = json.loads(raw_text)
            items = (raw.get('translations') if isinstance(raw, dict) else []) or []
            for pos, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                idx_s = str(item.get('id') or '').strip()
                m = re.search(r'\d+', idx_s)
                if m:
                    idx = int(m.group(0))
                elif len(items) == len(pending_quotes):
                    idx = pos
                else:
                    continue
                if 0 <= idx < len(pending_quotes):
                    tr = ax._norm(item.get('translation_fa'))
                    orig = pending_quotes[idx]
                    if tr and tr != ax._norm(orig):
                        quote_trans[orig] = tr
                        quote_src[orig] = 'ollama'
        except Exception:
            pass
        finally:
            adapter.json_schema = prev_schema
            adapter.predict_override = prev_pred

    enriched = []
    for ev in verified_evidence:
        q = ev['quote']
        rec = by_id.get(ev['evidence_id'], {})
        persian = is_persian_text(q)
        enriched.append({
            **ev,
            'quote_language': 'fa' if persian else 'en',
            'translation_fa': None if persian else quote_trans.get(q),
            'translation_source': None if persian else quote_src.get(q),
            'source_name': rec.get('source_name'),
            'published_at': rec.get('published_at'),
            'published_at_fa': ax._date_fa(rec.get('published_at')) if rec else None,
        })
    return enriched, tr_resp


def _citation_dict(r):
    return {
        'evidence_id': r['evidence_id'],
        'type': r.get('type', 'news'),
        'record_id': r['record_id'],
        'title': r.get('title', ''),
        'title_original': r.get('title_original', r.get('title', '')),
        'source_name': r.get('source_name'),
        'published_at': r.get('published_at'),
        'canonical_url': r.get('canonical_url'),
        'internal_url': r.get('internal_url', f"/news/{r['record_id']}"),
        'category_label': r.get('category_label'),
    }


def _candidate_citations(candidates, *, limit=6):
    return [_citation_dict(r) for r in candidates[:limit]]


def compose_answer(plan, verified_evidence, candidates, *, skipped_reason=None, fallback_reason=None):
    """Deterministically compose a Persian-labelled, citation-backed answer from verified evidence."""
    if plan.get('intent') == 'out_of_contract':
        reason = plan.get('out_of_contract_reason') or 'analysis'
        return {
            'answer': INSUFFICIENT_FA,
            'kind': 'rejected',
            'confidence': 'low',
            'citations': [],
            'facts': [],
            'limitations': [OUT_OF_CONTRACT_FA.get(reason, OUT_OF_CONTRACT_FA['analysis'])],
        }

    if skipped_reason in ('list_records_deterministic', 'news_discovery_deterministic') and candidates:
        cites = _candidate_citations(candidates, limit=6)
        return {
            'answer': 'خبرهای مرتبط بازیابی‌شده از منابع سامانه در کارت‌های زیر نمایش داده شده‌اند.',
            'kind': 'answer',
            'confidence': 'high',
            'citations': cites,
            'facts': [],
            'limitations': [],
        }

    if fallback_reason and candidates:
        reason_fa = FALLBACK_REASON_FA.get(fallback_reason, FALLBACK_REASON_FA['extraction_error'])
        cites = _candidate_citations(candidates, limit=6)
        return {
            'answer': 'استخراج نقل‌قول تأییدشده توسط مدل انجام نشد؛ خبرهای مرتبط بازیابی‌شده از جست‌وجو در کارت‌های زیر نمایش داده شده‌اند (این نتایج پاسخ تأییدشده‌ی استخراج‌شده نیستند).',
            'kind': 'extraction_fallback',
            'confidence': 'low',
            'citations': cites,
            'facts': [],
            'fallback_reason': fallback_reason,
            'limitations': [
                reason_fa,
                'موارد زیر صرفاً خبرهای مرتبط بازیابی‌شده از جست‌وجو هستند و پاسخ تأییدشده‌ی استخراج‌شده از متن مقالات محسوب نمی‌شوند.',
            ],
        }

    if not verified_evidence:
        return {
            'answer': INSUFFICIENT_FA,
            'kind': 'no_evidence',
            'confidence': 'low',
            'citations': [],
            'facts': [],
            'limitations': ['در اسناد بازیابی‌شده، نقل‌قول مستقیم و تأییدشده‌ای که به این پرسش پاسخ دهد پیدا نشد.'],
        }

    by_id = {r['evidence_id']: r for r in candidates}
    lines = []
    cites = []
    seen_cites = set()
    structured_facts = []
    for ev in verified_evidence:
        r = by_id[ev['evidence_id']]
        dt = ev.get('published_at_fa') or ax._date_fa(r.get('published_at'))
        src = ev.get('source_name') or r.get('source_name') or 'منبع نامشخص'
        quote_lang = ev.get('quote_language') or ('fa' if is_persian_text(ev['quote']) else 'en')
        tr_fa = ev.get('translation_fa')
        block = [f'به گزارش {src} ({dt}):', f'«{ev["quote"]}»']
        if tr_fa and quote_lang != 'fa':
            block.append(f'«{tr_fa}»')
        lines.append('\n'.join(block) + f' [{ev["evidence_id"]}]')
        structured_facts.append({
            'evidence_id': ev['evidence_id'],
            'quote': ev['quote'],
            'quote_language': quote_lang,
            'translation_fa': tr_fa if quote_lang != 'fa' else None,
            'translation_source': ev.get('translation_source'),
            'source_name': src,
            'published_at': r.get('published_at'),
            'published_at_fa': dt,
        })
        if ev['evidence_id'] not in seen_cites:
            seen_cites.add(ev['evidence_id'])
            cites.append(_citation_dict(r))

    return {
        'answer': '\n\n'.join(lines),
        'kind': 'answer',
        'confidence': 'medium',
        'citations': cites,
        'facts': structured_facts,
        'limitations': [],
    }
