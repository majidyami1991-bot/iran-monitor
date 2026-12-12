"""Comprehensive offline tests for the restored & improved AI Assistant.

Covers all 14 verification scenarios using isolated mocks (no live GPU/Ollama
or production DB mutations).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException

ROOT = Path(__file__).resolve().parents[2]
API_DIR = ROOT / 'apps' / 'api'
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

import assistant as asst
import assistant_interpret as ai_interp
import auth
import retrieval


def _route_map():
    app = FastAPI()
    asst.register_assistant(app)
    return {r.path: r.endpoint for r in app.routes if hasattr(r, 'endpoint')}


class _FakeResponse:
    def __init__(self, raw_text: str, tokens_in: int = 12, tokens_out: int = 18):
        self.raw_text = raw_text
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out


class _FakeAdapter:
    def __init__(self, responses=None, exc=None):
        self._responses = list(responses or [])
        self._exc = exc
        self.calls = []
        self.json_schema = None
        self.predict_override = None

    def complete(self, system: str, user_msg: str):
        self.calls.append({'system': system, 'user_msg': user_msg, 'schema': self.json_schema})
        if self._exc is not None:
            raise self._exc
        if not self._responses:
            return _FakeResponse('{}')
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _FakeResponse(item)


def _sample_records():
    return [
        {
            'evidence_id': 'E1',
            'type': 'news',
            'record_id': 'item-1',
            'title': 'Boeing wins PAC-3 seeker contract',
            'title_original': 'Boeing wins PAC-3 seeker contract',
            'excerpt': 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.',
            'source_name': 'Defense News',
            'published_at': '2026-12-01T10:00:00+00:00',
            'canonical_url': 'https://example.test/1',
            'internal_url': '/news/item-1',
            'category_label': 'Defense',
        },
        {
            'evidence_id': 'E2',
            'type': 'news',
            'record_id': 'item-2',
            'title': 'CENTCOM reports maritime patrol',
            'title_original': 'CENTCOM reports maritime patrol',
            'excerpt': 'CENTCOM stated 12 vessels participated in the Red Sea patrol.',
            'source_name': 'CENTCOM',
            'published_at': '2026-12-02T12:00:00+00:00',
            'canonical_url': 'https://example.test/2',
            'internal_url': '/news/item-2',
            'category_label': 'Maritime',
        },
    ]


# 1. Persian question interpretation
def test_01_persian_question_interpretation():
    payload = json.dumps({
        'entities': ['بوئینگ', 'Boeing', 'PAC-3'],
        'keywords': ['قرارداد', 'موشک', 'contract'],
        'synonyms': ['پاتریوت'],
        'source_names': [],
        'date_from': None,
        'date_to': None,
        'intent': 'factual_lookup',
        'out_of_contract_reason': None,
    }, ensure_ascii=False)
    adapter = _FakeAdapter([payload])
    plan, _ = ai_interp.interpret_question('کدام منابع درباره قرارداد PAC-3 بوئینگ گزارش داده‌اند؟', adapter=adapter)
    assert plan['intent'] == 'factual_lookup'
    assert 'PAC-3' in plan['entities']
    assert 'بوئینگ' in plan['entities']
    assert plan['fallback_used'] is False
    assert 'CURRENT_UTC_DATE:' in adapter.calls[0]['user_msg']


# 2. English question interpretation
def test_02_english_question_interpretation():
    payload = json.dumps({
        'entities': ['CENTCOM'],
        'keywords': ['Red Sea', 'patrol', 'دریای سرخ'],
        'synonyms': [],
        'source_names': ['CENTCOM'],
        'date_from': '2026-12-01',
        'date_to': '2026-12-04',
        'intent': 'factual_lookup',
        'out_of_contract_reason': None,
    })
    adapter = _FakeAdapter([payload])
    plan, _ = ai_interp.interpret_question('What did CENTCOM report in the Red Sea?', adapter=adapter)
    assert 'CENTCOM' in plan['entities']
    assert 'Red Sea' in plan['keywords']
    assert plan['date_from'] == '2026-12-01'


# 3. Named-entity / source queries preserve original terms
def test_03_named_entity_preserves_original_terms():
    plan = ai_interp.deterministic_interpret('گزارش CENTCOM درباره PAC-3 چیست؟')
    joined = ' '.join(plan.get('keywords', []) + plan.get('entities', []))
    assert 'CENTCOM' in joined or 'centcom' in joined.lower()
    assert 'PAC-3' in joined or 'pac' in joined.lower()


# 4. Date constraints (explicit & deterministic window)
def test_04_date_constraints_deterministic_and_llm():
    plan = ai_interp.deterministic_interpret('اخبار ۲۴ ساعت گذشته درباره موشک')
    assert plan.get('date_from') is not None
    assert plan.get('window_label') in ('24h', '7d', '30d', 'all')


# 5. Stage B full-text passage retrieval only for Stage A candidates
def test_05_stage_b_passage_retrieval(monkeypatch):
    candidates = [
        {'type': 'news', 'record_id': 'item-1', 'title': 'PAC-3', 'summary': 'short summary'},
        {'type': 'x', 'record_id': 'x-1', 'title': 'Tweet', 'summary': 'tweet text'},
    ]

    class _FakeRes:
        def fetchall(self):
            return [{'item_id': 'item-1', 'original_text': 'Intro paragraph.\n\nBoeing received a $2.1B contract for PAC-3 seekers in 2026.', 'extraction_status': 'available'}]

    class _FakeConn:
        def execute(self, sql, params=None):
            if 'news_item_content' in sql:
                assert params[0] == ['item-1', 'x-1']
            return _FakeRes()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(retrieval.psycopg, 'connect', lambda *a, **k: _FakeConn())
    out = retrieval.fetch_stage_b_passages('postgresql://test', candidates, ['PAC-3', 'Boeing'])
    assert 'PAC-3 seekers' in out[0]['excerpt']
    assert 'tweet text' in out[1]['excerpt']


# 6. list_records bypasses 2nd LLM call
def test_06_list_records_skips_second_llm_call():
    plan = {'intent': 'list_records', 'entities': ['CENTCOM'], 'keywords': ['patrol']}
    records = _sample_records()
    skip, reason = ai_interp.should_skip_extraction(plan, records)
    assert skip is True and reason == 'list_records_deterministic'
    skip0, reason0 = ai_interp.should_skip_extraction({'intent': 'factual_lookup'}, [])
    assert skip0 is True and reason0 == 'no_candidates'
    skip1, _ = ai_interp.should_skip_extraction({'intent': 'factual_lookup'}, records)
    assert skip1 is False

    composed = ai_interp.compose_answer(plan, [], records, skipped_reason='list_records_deterministic')
    assert composed['kind'] == 'answer'
    assert [c['evidence_id'] for c in composed['citations']] == ['E1', 'E2']
    assert records[0]['title'] not in composed['answer']
    assert records[1]['title'] not in composed['answer']


# 7. Conflicting sources are both preserved
def test_07_conflicting_sources_preserved():
    records = [
        {
            'evidence_id': 'E1', 'type': 'news', 'record_id': 'c1', 'title': 'Source A',
            'excerpt': 'Medics said at least 20 people were wounded in the clash.',
            'source_name': 'Source A', 'published_at': '2026-12-01T10:00:00+00:00',
            'canonical_url': 'https://a.test/1', 'internal_url': '/news/c1',
        },
        {
            'evidence_id': 'E2', 'type': 'news', 'record_id': 'c2', 'title': 'Source B',
            'excerpt': 'Military officials said 12 soldiers were wounded in the clash.',
            'source_name': 'Source B', 'published_at': '2026-12-01T11:00:00+00:00',
            'canonical_url': 'https://b.test/2', 'internal_url': '/news/c2',
        },
    ]
    extracted = {
        'evidence': [
            {'record_id': 'E1', 'quote': 'Medics said at least 20 people were wounded in the clash.'},
            {'record_id': 'E2', 'quote': 'Military officials said 12 soldiers were wounded in the clash.'},
        ],
        'insufficient': False,
    }
    valid, problems = ai_interp.validate_extracted_evidence(extracted, records)
    assert len(valid) == 2 and not problems
    composed = ai_interp.compose_answer({'intent': 'comparison'}, valid, records)
    assert '20' in composed['answer'] and '12' in composed['answer']
    assert '[E1]' in composed['answer'] and '[E2]' in composed['answer']


# 8. Insufficient evidence (0 candidates)
def test_08_insufficient_evidence_zero_candidates():
    composed = ai_interp.compose_answer({'intent': 'factual_lookup'}, [], [])
    assert composed['kind'] == 'no_evidence'
    assert composed['confidence'] == 'low'
    assert composed['citations'] == []


# 9. Out-of-contract refusal (non-grounded / speculative / advice)
def test_09_out_of_contract_refusal():
    plan = ai_interp.deterministic_interpret('آینده جنگ چه می‌شود؟ پیش‌بینی کن')
    assert plan['intent'] == 'out_of_contract'
    assert plan['out_of_contract_reason'] == 'prediction'
    composed = ai_interp.compose_answer(plan, [], [])
    assert composed['kind'] == 'rejected'


# 10. Invalid JSON & fabricated quotes rejected
def test_10_invalid_json_and_fabricated_quotes_rejected():
    bad_adapter = _FakeAdapter(['not valid json {{{'])
    plan, _ = ai_interp.interpret_question('وضعیت دریای سرخ چیست؟', adapter=bad_adapter)
    assert plan['fallback_used'] is True

    records = _sample_records()
    fabricated = {
        'evidence': [{'record_id': 'E1', 'quote': 'Boeing cancelled all PAC-3 contracts immediately.'}],
        'insufficient': False,
    }
    valid, problems = ai_interp.validate_extracted_evidence(fabricated, records)
    assert valid == []
    assert any(p.startswith('not_verbatim') for p in problems)


# 11. Ollama unavailability / timeout fallback
def test_11_ollama_unavailable_timeout_fallback():
    err_adapter = _FakeAdapter(exc=TimeoutError('ollama timed out'))
    plan, _ = ai_interp.interpret_question('گزارش بوئینگ چیست؟', adapter=err_adapter)
    assert plan['fallback_used'] is True
    assert plan['keywords']


# 12. Auth, admin-only endpoints, conversation ownership & unrestricted public news access
def test_12_auth_ownership_and_public_news_access(monkeypatch):
    routes = _route_map()
    # Unauthenticated -> 401
    monkeypatch.setattr(asst, 'get_user_from_token', lambda token: None)
    with pytest.raises(HTTPException) as exc_unauth:
        routes['/api/v1/assistant/status'](SimpleNamespace(headers={}))
    assert exc_unauth.value.status_code == 401

    class _FakeStatusConn:
        def cursor(self, *a, **k):
            return self

        def execute(self, *a, **k):
            return SimpleNamespace(fetchone=lambda: {'n': 0}, fetchall=lambda: [])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    # Ordinary authenticated user (any role/clearance) can access assistant endpoints
    for low_user in (
        {'id': 2, 'username': 'viewer1', 'role': 'viewer', 'clearance_level': 'Level 1 (Unclassified)'},
        {'id': 3, 'username': 'analyst1', 'role': 'analyst', 'clearance_level': 'Level 2 (Restricted)'},
    ):
        monkeypatch.setattr(asst, 'get_user_from_token', lambda token, u=low_user: u)
        monkeypatch.setattr(auth, 'get_user_from_token', lambda token, u=low_user: u)
        monkeypatch.setattr(asst, '_runtime_cfg', lambda: {'enabled_assistant': False, 'base_url': 'http://x', 'model_assistant': 'qwen3:8b', 'timeout_seconds': 30, 'max_concurrency': 1})
        monkeypatch.setattr(asst, '_probe_ollama', lambda *a, **k: (False, False))
        monkeypatch.setattr(asst, '_db', lambda: _FakeStatusConn())
        st = routes['/api/v1/assistant/status'](SimpleNamespace(headers={'x-im-token': 'tok'}))
        assert st['enabled'] is False

        # Non-admin -> 403 on administrative endpoints
        with pytest.raises(HTTPException) as exc_usage:
            routes['/api/v1/assistant/usage'](SimpleNamespace(headers={'x-im-token': 'tok'}))
        assert exc_usage.value.status_code == 403

        with pytest.raises(HTTPException) as exc_models:
            routes['/api/v1/local-ai/models'](SimpleNamespace(headers={'x-im-token': 'tok'}))
        assert exc_models.value.status_code == 403

    # Session ownership isolation: user 99 cannot read user 2's session
    monkeypatch.setattr(asst, 'get_user_from_token', lambda token: {'id': 99, 'username': 'other', 'role': 'analyst'})

    class _FakeSessConn:
        def execute(self, sql, params=None):
            if 'FROM assistant_sessions' in sql:
                return SimpleNamespace(fetchone=lambda: {'session_id': 's-2', 'user_id': 2})
            return SimpleNamespace(fetchall=lambda: [])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(asst, '_db', lambda: _FakeSessConn())
    with pytest.raises(HTTPException) as exc_own:
        routes['/api/v1/assistant/sessions/{session_id}']('s-2', SimpleNamespace(headers={'x-im-token': 'tok'}))
    assert exc_own.value.status_code == 403

    # Public news sources (CENTCOM, CSIS, Army Recognition) have no min_clearance_level restriction
    captured = {}

    class _FakeRes:
        def fetchall(self):
            return []

    class _FakeConn:
        def execute(self, sql, params=None):
            if params and 'likes' in params:
                captured['sql'] = sql
            return _FakeRes()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(retrieval.psycopg, 'connect', lambda *a, **k: _FakeConn())
    retrieval.search_stage_a('postgresql://test', {'keywords': ['CENTCOM', 'CSIS', 'Army Recognition']}, limit=5)
    assert 'min_clearance_level' not in captured['sql']


# 13. Restart recovery of assistant_jobs
def test_13_restart_recovery_marks_stale_jobs(monkeypatch):
    executed = []

    class _FakeConn:
        def execute(self, sql, params=None):
            executed.append(sql)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(asst, '_db', lambda: _FakeConn())
    asst._init_assistant_schema()
    joined = '\n'.join(executed)
    assert 'assistant_jobs' in joined
    assert 'server_restarted' in joined


# 14. Cancellation & clickable citations
def test_14_cancellation_and_citations(monkeypatch):
    composed = ai_interp.compose_answer(
        {'intent': 'factual_lookup'},
        [{'evidence_id': 'E1', 'quote': 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.'}],
        _sample_records(),
    )
    assert '[E1]' in composed['answer']
    assert composed['citations'][0]['internal_url'] == '/news/item-1'

    routes = _route_map()
    monkeypatch.setattr(asst, '_require_user', lambda request: {'id': 'u1', 'username': 'analyst', 'clearance_level': 'secret'})
    monkeypatch.setattr(asst, '_require_origin', lambda origin: None)

    class _FakeConn:
        def execute(self, sql, params=None):
            return SimpleNamespace(fetchone=lambda: None)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(asst, '_db', lambda: _FakeConn())
    asst._JOBS['req-1'] = asst.Job('req-1', 'sess-1', 'test', user_id='u1')
    try:
        out = routes['/api/v1/assistant/requests/{request_id}/cancel']('req-1', SimpleNamespace(headers={'x-im-token': 'tok'}), None)
        assert asst._JOBS['req-1'].cancel.is_set() or out['status'] == 'cancelled'
    finally:
        asst._JOBS.pop('req-1', None)


def _patch_answer_runtime(monkeypatch, records):
    from contextlib import nullcontext
    import ai_gateway as gw_mod

    class _NoopConn:
        def execute(self, *a, **k):
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(asst, '_db', lambda: _NoopConn())
    monkeypatch.setattr(asst, '_runtime_cfg', lambda: {
        'enabled_assistant': True, 'base_url': 'http://127.0.0.1:11434',
        'model_assistant': 'qwen3:8b', 'timeout_seconds': 30, 'max_concurrency': 1,
    })
    monkeypatch.setattr(asst.local_ai, 'inference_lock', lambda *a, **k: nullcontext())
    monkeypatch.setattr(asst.local_ai, 'make_room_for', lambda *a, **k: None)
    monkeypatch.setattr(retrieval, 'search_stage_a', lambda *a, **k: list(records))
    monkeypatch.setattr(retrieval, 'fetch_stage_b_passages', lambda dsn, cands, terms, **k: cands)
    monkeypatch.setattr(ai_interp, '_lookup_stored_quote_translations', lambda *a, **k: {})
    monkeypatch.setattr(asst, '_save_answer', lambda *a, **k: None)
    monkeypatch.setattr(asst, '_log', lambda *a, **k: None)
    return gw_mod


# 15. General news-discovery routing vs conservative specific-fact extraction
def test_15_news_discovery_routing_conservative():
    records = _sample_records()

    # General discovery questions skip extraction even if LLM labels intent as factual_lookup
    for q in (
        'چه خبری در مورد F-16 داریم؟',
        'اخبار مرتبط با راینمتال',
        'آخرین اخبار درباره بوئینگ',
        'What news do we have about F-16?',
        'Any news on CENTCOM?',
    ):
        det = ai_interp.deterministic_interpret(q)
        assert det['intent'] == 'list_records', q
        skip, reason = ai_interp.should_skip_extraction({'intent': 'factual_lookup'}, records, question=q)
        assert skip is True and reason == 'news_discovery_deterministic', q

    # Specific factual / attribution / comparison questions MUST still use extraction
    for q in (
        'کدام منابع درباره قرارداد F/A-XX بوئینگ گزارش داده‌اند؟',
        'درباره آزمایش موشک هایپرسونیک کره شمالی چه گزارش شده است؟',
        'چند فروند F-16 تحویل داده شد؟',
        'تفاوت روایت منابع درباره سقوط F-16 در میشیگان چیست؟',
        'How many F-16s were delivered?',
        'What did CENTCOM report in the Red Sea?',
    ):
        skip, reason = ai_interp.should_skip_extraction({'intent': 'factual_lookup'}, records, question=q)
        assert skip is False and reason is None, q


# 16. Extraction limits: output budget, bounded candidate batch, bounded quote count
def test_16_extraction_limits_and_bounded_batch():
    many_records = [
        {
            'evidence_id': f'E{i}', 'type': 'news', 'record_id': f'item-{i}',
            'title': f'Article {i} about F-16', 'title_original': f'Article {i} about F-16',
            'excerpt': f'Exact sentence number {i} reporting F-16 flight test details from source {i}.',
            'source_name': f'Source {i}', 'published_at': '2026-12-01T10:00:00+00:00',
            'canonical_url': f'https://example.test/{i}', 'internal_url': f'/news/item-{i}',
        }
        for i in range(1, 11)
    ]

    captured_pred = []

    class _TrackingAdapter(_FakeAdapter):
        def complete(self, system: str, user_msg: str):
            captured_pred.append(self.predict_override)
            return super().complete(system, user_msg)

    payload = json.dumps({
        'evidence': [
            {'record_id': f'E{i}', 'quote': f'Exact sentence number {i} reporting F-16 flight test details from source {i}.'}
            for i in range(1, 7)
        ],
        'insufficient': False,
    })
    adapter = _TrackingAdapter([payload])
    verified, problems, _ = ai_interp.run_evidence_extraction(
        'جزئیات آزمایش F-16 چیست؟', many_records, adapter=adapter, neutralise=lambda s: s
    )
    assert captured_pred == [ai_interp.EXTRACT_NUM_PREDICT]
    assert ai_interp.EXTRACT_NUM_PREDICT > 512
    assert f'id="E{ai_interp.MAX_EXTRACT_CANDIDATES}"' in adapter.calls[0]['user_msg']
    assert f'id="E{ai_interp.MAX_EXTRACT_CANDIDATES + 1}"' not in adapter.calls[0]['user_msg']
    assert len(verified) <= ai_interp.MAX_EXTRACT_QUOTES
    assert not problems


# 17. Truncated model output recovers gracefully without retrying or fabricating
def test_17_answer_truncated_output_recovers_gracefully_without_retry(monkeypatch):
    records = _sample_records()
    gw_mod = _patch_answer_runtime(monkeypatch, records)
    interp_json = json.dumps({
        'entities': ['F-16'], 'keywords': ['sقوط'], 'synonyms': [], 'source_names': [],
        'date_from': None, 'date_to': None, 'intent': 'factual_lookup', 'out_of_contract_reason': None,
    })
    adapter = _FakeAdapter([interp_json, gw_mod.GatewayError('output_truncated_num_predict')])
    job = asst.Job('req-trunc', 'sess-1', 'چند فروند F-16 سقوط کرد؟')
    asst.answer(job, adapter=adapter)

    assert len(adapter.calls) == 2  # 1 interpret + 1 extract, no retry
    assert job.status == 'done'
    res = job.result
    assert res['kind'] == 'extraction_fallback'
    assert res['fallback_reason'] == 'output_truncated'
    assert res['facts'] == []
    assert res['confidence'] == 'low'
    assert len(res['citations']) == 2
    assert [c['evidence_id'] for c in res['citations']] == ['E1', 'E2']
    assert records[0]['title'] not in res['answer']
    assert records[1]['title'] not in res['answer']
    assert 'پاسخ تأییدشده' in ' '.join(res['limitations'])


# 18. Invalid JSON in extraction recovers gracefully without retrying or fabricating
def test_18_answer_invalid_json_recovers_gracefully_without_retry(monkeypatch):
    records = _sample_records()
    _patch_answer_runtime(monkeypatch, records)
    interp_json = json.dumps({
        'entities': ['PAC-3'], 'keywords': ['قرارداد'], 'synonyms': [], 'source_names': [],
        'date_from': None, 'date_to': None, 'intent': 'factual_lookup', 'out_of_contract_reason': None,
    })
    adapter = _FakeAdapter([interp_json, '{"evidence": [{"record_id": "E1"'])
    job = asst.Job('req-json', 'sess-1', 'ارزش قرارداد PAC-3 چقدر بود؟')
    asst.answer(job, adapter=adapter)

    assert len(adapter.calls) == 2  # no retry
    assert job.status == 'done'
    res = job.result
    assert res['kind'] == 'extraction_fallback'
    assert res['fallback_reason'] == 'invalid_json'
    assert res['facts'] == []
    assert len(res['citations']) == 2


# 19. Ollama timeout in extraction recovers gracefully without retrying or fabricating
def test_19_answer_ollama_timeout_recovers_gracefully_without_retry(monkeypatch):
    records = _sample_records()
    gw_mod = _patch_answer_runtime(monkeypatch, records)
    interp_json = json.dumps({
        'entities': ['CENTCOM'], 'keywords': ['Red Sea'], 'synonyms': [], 'source_names': [],
        'date_from': None, 'date_to': None, 'intent': 'factual_lookup', 'out_of_contract_reason': None,
    })
    adapter = _FakeAdapter([interp_json, gw_mod.GatewayError('transient_timeout:chat')])
    job = asst.Job('req-timeout', 'sess-1', 'CENTCOM در دریای سرخ چه اعلام کرد؟')
    asst.answer(job, adapter=adapter)

    assert len(adapter.calls) == 2  # no retry
    assert job.status == 'done'
    res = job.result
    assert res['kind'] == 'extraction_fallback'
    assert res['fallback_reason'] == 'timeout'
    assert res['facts'] == []
    assert len(res['citations']) == 2


# 20. General news-discovery question «چه خبری در مورد F-16 داریم؟» skips extraction even if LLM returns factual_lookup
def test_20_answer_news_discovery_f16_skips_extraction_even_if_llm_says_factual(monkeypatch):
    records = _sample_records()
    _patch_answer_runtime(monkeypatch, records)
    interp_json = json.dumps({
        'entities': ['F-16'], 'keywords': ['خبر'], 'synonyms': [], 'source_names': [],
        'date_from': None, 'date_to': None, 'intent': 'factual_lookup', 'out_of_contract_reason': None,
    }, ensure_ascii=False)
    adapter = _FakeAdapter([interp_json])
    job = asst.Job('req-f16', 'sess-1', 'چه خبری در مورد F-16 داریم؟')
    asst.answer(job, adapter=adapter)

    assert len(adapter.calls) == 1  # only interpretation, extraction skipped
    assert job.status == 'done'
    res = job.result
    assert res['kind'] == 'answer'
    assert res['skipped_extraction'] is True
    assert res['skip_reason'] == 'news_discovery_deterministic'
    assert len(res['citations']) == 2
    assert [c['evidence_id'] for c in res['citations']] == ['E1', 'E2']
    assert records[0]['title'] not in res['answer']
    assert records[1]['title'] not in res['answer']


# 21. Structured evidence & quick Persian translations for multiple sources
def test_21_verified_answer_has_structured_facts_and_quick_translations():
    records = _sample_records()
    verified = [
        {'evidence_id': 'E1', 'quote': 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.'},
        {'evidence_id': 'E2', 'quote': 'CENTCOM stated 12 vessels participated in the Red Sea patrol.'},
    ]
    tr_json = json.dumps({
        'translations': [
            {'id': '0', 'translation_fa': 'بوئینگ قراردادی ۲.۱ میلیارد دلاری برای جست‌وجوگرهای PAC-3 از ارتش آمریکا دریافت کرد.'},
            {'id': '1', 'translation_fa': 'سنتکام اعلام کرد ۱۲ شناور در گشت دریای سرخ شرکت داشتند.'},
        ],
    }, ensure_ascii=False)
    adapter = _FakeAdapter([tr_json])
    enriched, tr_resp = ai_interp.translate_verified_evidence(verified, records, adapter=adapter)
    assert tr_resp is not None
    assert len(adapter.calls) == 1
    assert enriched[0]['quote_language'] == 'en'
    assert 'بوئینگ' in enriched[0]['translation_fa']
    assert enriched[1]['translation_source'] == 'ollama'

    composed = ai_interp.compose_answer({'intent': 'factual_lookup'}, enriched, records)
    assert composed['kind'] == 'answer'
    assert composed['limitations'] == []  # generic boilerplate removed
    assert len(composed['facts']) == 2
    assert composed['facts'][0]['quote'] == verified[0]['quote']
    assert composed['facts'][0]['source_name'] == 'Defense News'
    assert '\n«' + verified[0]['quote'] + '»\n«' in composed['answer']


# 22. Already-Persian quotations skip redundant translation
def test_22_persian_quote_skips_redundant_translation():
    records = [{
        'evidence_id': 'E1', 'type': 'news', 'record_id': 'fa-1',
        'title': 'گزارش رزمایش دریایی', 'excerpt': 'نیروی دریایی از برگزاری رزمایش در تنگه هرمز خبر داد.',
        'source_name': 'ایرنا', 'published_at': '2026-12-05T10:00:00+00:00',
        'canonical_url': 'https://example.test/fa1', 'internal_url': '/news/fa-1',
    }]
    verified = [{'evidence_id': 'E1', 'quote': 'نیروی دریایی از برگزاری رزمایش در تنگه هرمز خبر داد.'}]
    adapter = _FakeAdapter([])
    enriched, tr_resp = ai_interp.translate_verified_evidence(verified, records, adapter=adapter)
    assert tr_resp is None
    assert len(adapter.calls) == 0  # no translation call made
    assert enriched[0]['quote_language'] == 'fa'
    assert enriched[0]['translation_fa'] is None
    composed = ai_interp.compose_answer({'intent': 'factual_lookup'}, enriched, records)
    assert composed['facts'][0]['translation_fa'] is None
    assert composed['limitations'] == []


# 23. Translation failure still preserves verified original quotations
def test_23_translation_failure_preserves_verified_quote():
    records = _sample_records()
    verified = [{'evidence_id': 'E1', 'quote': 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.'}]
    adapter = _FakeAdapter(exc=TimeoutError('translation timeout'))
    enriched, _ = ai_interp.translate_verified_evidence(verified, records, adapter=adapter)
    assert enriched[0]['quote'] == verified[0]['quote']
    assert enriched[0]['translation_fa'] is None
    composed = ai_interp.compose_answer({'intent': 'factual_lookup'}, enriched, records)
    assert composed['kind'] == 'answer'
    assert verified[0]['quote'] in composed['answer']


# 24. End-to-end answer() with extraction + translation + no boilerplate
def test_24_end_to_end_answer_with_translation_and_no_boilerplate(monkeypatch):
    records = _sample_records()
    _patch_answer_runtime(monkeypatch, records)
    interp_json = json.dumps({
        'entities': ['Boeing', 'PAC-3'], 'keywords': ['contract'], 'synonyms': [], 'source_names': [],
        'date_from': None, 'date_to': None, 'intent': 'factual_lookup', 'out_of_contract_reason': None,
    })
    extract_json = json.dumps({
        'evidence': [{'record_id': 'E1', 'quote': 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.'}],
        'insufficient': False,
    })
    tr_json = json.dumps({
        'translations': [{'id': '0', 'translation_fa': 'بوئینگ قراردادی ۲.۱ میلیارد دلاری برای جست‌وجوگرهای PAC-3 دریافت کرد.'}],
    }, ensure_ascii=False)
    adapter = _FakeAdapter([interp_json, extract_json, tr_json])
    job = asst.Job('req-e2e', 'sess-1', 'ارزش قرارداد PAC-3 بوئینگ چقدر بود؟')
    asst.answer(job, adapter=adapter)

    assert len(adapter.calls) == 3  # interpret + extract + translate
    assert job.status == 'done'
    res = job.result
    assert res['kind'] == 'answer'
    assert res['limitations'] == []
    assert len(res['facts']) == 1
    assert res['facts'][0]['quote'] == 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.'
    assert res['facts'][0]['translation_fa'] == 'بوئینگ قراردادی ۲.۱ میلیارد دلاری برای جست‌وجوگرهای PAC-3 دریافت کرد.'


# 25. Translation handles alphabetic IDs (e.g. A/B/C) emitted by qwen3:8b
def test_25_translation_handles_alpha_ids_like_qwen3():
    records = _sample_records()
    verified = [
        {'evidence_id': 'E1', 'quote': 'Boeing received a $2.1B contract for PAC-3 seekers from the US Army.'},
        {'evidence_id': 'E2', 'quote': 'CENTCOM stated 12 vessels participated in the Red Sea patrol.'},
    ]
    tr_json = json.dumps({
        'translations': [
            {'id': 'A', 'translation_fa': 'بوئینگ قراردادی ۲.۱ میلیارد دلاری دریافت کرد.'},
            {'id': 'B', 'translation_fa': 'سنتکام اعلام کرد ۱۲ شناور در گشت شرکت داشتند.'},
        ],
    }, ensure_ascii=False)
    adapter = _FakeAdapter([tr_json])
    enriched, _ = ai_interp.translate_verified_evidence(verified, records, adapter=adapter)
    assert enriched[0]['translation_fa'] == 'بوئینگ قراردادی ۲.۱ میلیارد دلاری دریافت کرد.'
    assert enriched[1]['translation_fa'] == 'سنتکام اعلام کرد ۱۲ شناور در گشت شرکت داشتند.'


# 26. User-scoped individual question history & ownership-protected delete
def test_26_history_list_and_delete_ownership(monkeypatch):
    routes = _route_map()
    monkeypatch.setattr(asst, '_require_origin', lambda origin: None)
    monkeypatch.setattr(asst, '_require_user', lambda req: {'id': 2, 'username': 'viewer1', 'role': 'viewer'})

    deleted_sql = []

    class _FakeHistConn:
        def execute(self, sql, params=None):
            if 'FROM assistant_jobs' in sql and 'ORDER BY created_at DESC' in sql:
                return SimpleNamespace(fetchall=lambda: [
                    {'request_id': 'r-1', 'session_id': 's-1', 'question': 'F-16?', 'status': 'done', 'kind': 'answer', 'created_at': '2026-12-06', 'updated_at': '2026-12-06'},
                ])
            if 'SELECT user_id, session_id FROM assistant_jobs' in sql:
                return SimpleNamespace(fetchone=lambda: {'user_id': 2, 'session_id': 's-1'})
            if 'DELETE FROM assistant_jobs' in sql:
                deleted_sql.append(sql)
                return SimpleNamespace(rowcount=1)
            if 'SELECT 1 FROM assistant_jobs' in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if 'DELETE FROM assistant_sessions' in sql:
                deleted_sql.append(sql)
                return SimpleNamespace(rowcount=1)
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(asst, '_db', lambda: _FakeHistConn())
    hist = routes['/api/v1/assistant/history'](SimpleNamespace(headers={'x-im-token': 'tok'}), limit=40)
    assert len(hist['items']) == 1 and hist['items'][0]['request_id'] == 'r-1'

    res = routes['/api/v1/assistant/history/{request_id}']('r-1', SimpleNamespace(headers={'x-im-token': 'tok'}), None)
    assert res == {'deleted': True, 'request_id': 'r-1'}
    assert len(deleted_sql) == 2

    # Other user cannot delete user 2's job -> 403
    monkeypatch.setattr(asst, '_require_user', lambda req: {'id': 99, 'username': 'other', 'role': 'viewer'})
    with pytest.raises(HTTPException) as exc:
        routes['/api/v1/assistant/history/{request_id}']('r-1', SimpleNamespace(headers={'x-im-token': 'tok'}), None)
    assert exc.value.status_code == 403
