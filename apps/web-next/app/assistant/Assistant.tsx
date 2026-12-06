'use client';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { ChevronDown, ChevronUp, ExternalLink, History, Send, Square, Trash2 } from 'lucide-react';
import { Shell } from '../design/Shell';
import { useApi } from '../design/useApi';
import { fmt, fmtDateTime, safeUrl } from '../design/format';
import { Empty, PageHead, Tag } from '../design/ui';
import { usePrefs } from '../design/prefs';

/** «دستیار هوشمند» — single-question Q&A workspace grounded in Defence Monitor's
 *  own records. Talks only to /api/v1/assistant/* and renders every model or
 *  collected string as a React text node. */

interface InterpretedPlan {
  intent?: string;
  entities?: string[];
  keywords?: string[];
  date_from?: string | null;
  date_to?: string | null;
  fallback_used?: boolean;
}
interface Citation {
  evidence_id: string; type: 'news' | 'x'; record_id: string; title: string; title_original: string | null;
  source_name: string | null; published_at: string | null; canonical_url: string | null; internal_url: string;
  category_label: string | null;
}
interface FactItem {
  evidence_id: string;
  quote: string;
  quote_language?: string;
  translation_fa?: string | null;
  translation_source?: string | null;
  source_name?: string | null;
  published_at?: string | null;
  published_at_fa?: string | null;
}
interface Result {
  answer: string; confidence: 'high' | 'medium' | 'low'; citations: Citation[]; limitations: string[];
  follow_up_suggestions: string[]; kind: 'answer' | 'no_evidence' | 'rejected' | 'extraction_fallback'; model: string; latency_ms: number;
  context_record_count: number; tokens_in: number | null; tokens_out: number | null; cache_hit: boolean; window: string;
  interpreted_plan?: InterpretedPlan | null; skipped_extraction?: boolean; skip_reason?: string | null;
  fallback_reason?: string | null; facts?: FactItem[];
}
interface ReqView {
  request_id: string; session_id: string; question?: string; status: string;
  queue_position: number; error: string | null; result?: Result;
}
interface HistoryItem {
  request_id: string; session_id: string; question: string; status: string;
  kind: string | null; created_at: string; updated_at: string;
}
interface HistoryResponse {
  items: HistoryItem[];
  retention_days: number;
}
interface Status {
  enabled: boolean; ai_state?: string; message_fa?: string | null; ollama_reachable: boolean; model_found: boolean; model: string; model_busy: boolean;
  translation_batch_running: boolean; queue_length: number; generating: boolean;
  limits: { max_records: number; history_turns: number; max_output_tokens: number; retention_days: number };
}

const TERMINAL = ['done', 'rejected', 'cancelled', 'error'];
const SUGGESTIONS = [
  'کدام منابع درباره قرارداد F/A-XX بوئینگ گزارش داده‌اند؟',
  'تفاوت روایت منابع درباره سقوط F-16 در میشیگان چیست؟',
  'درباره آزمایش موشک هایپرسونیک کره شمالی چه گزارش شده است؟',
  'اخبار مرتبط با راینمتال',
];
const SUGGESTIONS_EN = [
  'Which sources reported on Boeing’s F/A-XX contract?',
  'How do sources differ on the Michigan F-16 crash?',
  'What was reported about North Korea’s hypersonic missile test?',
  'News related to Rheinmetall',
];
const STATUS_FA: Record<string, string> = {
  queued: 'در صف پردازش محلی', retrieving: 'در حال جست‌وجو در داده‌های سامانه',
  waiting_for_model: 'مدل محلی مشغول است؛ درخواست شما در صف است', generating: 'در حال تولید پاسخ با مدل محلی',
};
const STATUS_EN: Record<string, string> = {
  queued: 'Queued for local processing', retrieving: 'Searching archive records',
  waiting_for_model: 'Local model busy; request queued', generating: 'Generating answer with local model',
};
const ERROR_FA: Record<string, string> = {
  queue_full: 'صف دستیار پر است؛ کمی بعد دوباره تلاش کنید.', rate_limited: 'تعداد درخواست‌ها زیاد است؛ یک دقیقه صبر کنید.',
  session_busy: 'پاسخ قبلی هنوز در حال آماده‌شدن است.', assistant_disabled: 'دستیار در این محیط غیرفعال است.',
  origin_not_allowed: 'درخواست از مبدأ مجاز ارسال نشده است.', provider_unreachable: 'مدل محلی در دسترس نیست.',
  provider_unavailable: 'سرویس مدل محلی موقتاً در دسترس نیست.', model_busy: 'مدل محلی مشغول است؛ زمان انتظار به پایان رسید.',
  transient_timeout: 'زمان پاسخ مدل محلی به پایان رسید.', output_truncated_num_predict: 'خروجی مدل به دلیل محدودیت طول پاسخ ناقص ماند.',
  unexpected_response_shape: 'خروجی مدل ساختار معتبری نداشت.', model_not_found: 'مدل پیکربندی‌شده در Ollama پیدا نشد.',
  model_identity_mismatch: 'هویت مدل پاسخ‌دهنده با مدل تأییدشده مطابقت نداشت.', model_digest_mismatch: 'نسخه (digest) مدل محلی با مقدار تأییدشده مطابقت نداشت.',
  local_ai_disabled: 'هوش مصنوعی محلی توسط اپراتور غیرفعال شده است.', ollama_host_not_permitted: 'نشانی سرور Ollama مجاز نیست.',
  ollama_model_not_configured: 'مدل دستیار پیکربندی نشده است.', request_invalid: 'درخواست ارسالی به مدل نامعتبر بود.',
  internal_error: 'خطای داخلی؛ هیچ پاسخی ساخته نشد.',
};
const ERROR_EN: Record<string, string> = {
  queue_full: 'Assistant queue is full; please try again shortly.', rate_limited: 'Too many requests; please wait a minute.',
  session_busy: 'Previous request is still being processed.', assistant_disabled: 'Assistant is disabled in this environment.',
  origin_not_allowed: 'Request origin is not permitted.', provider_unreachable: 'Local model is unreachable.',
  provider_unavailable: 'Local model service is temporarily unavailable.', model_busy: 'Local model is busy; wait timed out.',
  transient_timeout: 'Local model request timed out.', output_truncated_num_predict: 'Model output exceeded the length limit.',
  unexpected_response_shape: 'Model returned an invalid response shape.', model_not_found: 'Configured model was not found in Ollama.',
  model_identity_mismatch: 'Responding model identity did not match the approved model.', model_digest_mismatch: 'Local model digest did not match the approved digest.',
  local_ai_disabled: 'Local AI has been disabled by the operator.', ollama_host_not_permitted: 'Ollama server host is not permitted.',
  ollama_model_not_configured: 'Assistant model is not configured.', request_invalid: 'Model request was invalid.',
  internal_error: 'Internal error; no answer was produced.',
};

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const token = window.localStorage.getItem('iran_monitor_auth_token');
  return token ? { 'x-im-token': token } : {};
}
async function post<T>(path: string, body: unknown, method = 'POST'): Promise<{ ok: boolean; status: number; data: T & { detail?: unknown } }> {
  const r = await fetch('/api/v1/' + path, {
    method, cache: 'no-store',
    headers: { 'content-type': 'application/json', ...authHeaders() },
    body: method === 'DELETE' ? undefined : JSON.stringify(body ?? {}),
  });
  return { ok: r.ok, status: r.status, data: await r.json().catch(() => ({})) };
}

function AnswerText({ text, cites }: { text: string; cites: Map<string, number> }) {
  const parts = text.split(/(\[E\d{1,2}\])/g);
  return (
    <p className="as-answer prose-justify" dir="rtl" lang="fa">
      {parts.map((p, i) => {
        const m = /^\[(E\d{1,2})\]$/.exec(p);
        if (!m) return <span key={i}>{p}</span>;
        const n = cites.get(m[1]);
        return n ? <a key={i} href={`#cite-${m[1]}`} className="as-cite" aria-label={`سند ${fmt(n)}`}>[{fmt(n)}]</a> : null;
      })}
    </p>
  );
}

function CitationRow({ c, n, isEn }: { c: Citation; n: number; isEn: boolean }) {
  const ext = safeUrl(c.canonical_url);
  return (
    <li className="as-cite-item" id={`cite-${c.evidence_id}`}>
      <span className="as-evidence-n" aria-hidden="true">{fmt(n)}</span>
      <div className="as-evidence-body">
        <Link href={c.internal_url} className="as-evidence-title">{c.title}</Link>
        <div className="as-evidence-meta">
          <span>{c.type === 'x' ? (isEn ? 'X Post' : 'پست X') : (isEn ? 'News' : 'خبر')}</span>
          {c.source_name && <bdi>{c.source_name}</bdi>}
          {c.published_at && <time dateTime={c.published_at}>{fmtDateTime(c.published_at)}</time>}
          {ext && <a href={ext} target="_blank" rel="noopener noreferrer nofollow" className="sec-link">{isEn ? 'Original source' : 'منبع اصلی'} <ExternalLink size={12} /></a>}
        </div>
      </div>
    </li>
  );
}

function stripDuplicateListing(answer: string, r: Result): string {
  if (!r.citations.length || (!r.skipped_extraction && r.kind !== 'extraction_fallback')) {
    return answer;
  }
  const lines = answer.split('\n').filter((line) => !line.trimStart().startsWith('•'));
  return lines.join('\n').trim() || answer;
}

function EvidenceStatements({ facts, citations, cites, isEn }: { facts: FactItem[]; citations: Citation[]; cites: Map<string, number>; isEn: boolean }) {
  const byId = useMemo(() => new Map(citations.map((c) => [c.evidence_id, c])), [citations]);
  return (
    <div className="as-facts">
      {facts.map((f, idx) => {
        const cite = byId.get(f.evidence_id);
        const n = cites.get(f.evidence_id);
        const src = f.source_name ?? cite?.source_name ?? (isEn ? 'Unknown source' : 'منبع نامشخص');
        const rawDate = f.published_at ?? cite?.published_at;
        const dt = f.published_at_fa ?? (rawDate ? rawDate.slice(0, 10) : null);
        const isFa = f.quote_language === 'fa' || (!f.quote_language && /[\u0600-\u06FF]/.test(f.quote) && !/[A-Za-z]/.test(f.quote));
        return (
          <article key={`${f.evidence_id}-${idx}`} className="as-fact">
            <div className="as-fact-attr" dir={isEn ? 'ltr' : 'rtl'}>
              <span>{isEn ? 'According to ' : 'به گزارش '}<bdi>{src}</bdi>{dt ? ` (${dt})` : ''}:</span>
              {n && (
                <a href={`#cite-${f.evidence_id}`} className="as-cite" aria-label={isEn ? `Source ${fmt(n)}` : `سند ${fmt(n)}`}>
                  [{fmt(n)}]
                </a>
              )}
            </div>
            <blockquote className="as-fact-quote" dir={isFa ? 'rtl' : 'ltr'} lang={isFa ? 'fa' : 'en'}>
              «{f.quote}»
            </blockquote>
            {!isFa && f.translation_fa && !isEn && (
              <p className="as-fact-tr" dir="rtl" lang="fa" aria-label="ترجمه فارسی نقل‌قول">
                «{f.translation_fa}»
              </p>
            )}
          </article>
        );
      })}
    </div>
  );
}

function AnswerView({ question, r, isEn }: { question: string; r: Result; isEn: boolean }) {
  const cites = useMemo(() => new Map(r.citations.map((c, i) => [c.evidence_id, i + 1])), [r.citations]);
  const plan = r.interpreted_plan;
  const planTerms = [...(plan?.entities ?? []), ...(plan?.keywords ?? [])].slice(0, 8);
  const displayAnswer = stripDuplicateListing(r.answer, r);
  const hasStructuredFacts = r.kind === 'answer' && !r.skipped_extraction && Array.isArray(r.facts) && r.facts.length > 0;

  return (
    <section className={`as-answer-wrap as-kind-${r.kind}`} aria-label={isEn ? 'Assistant response' : 'پاسخ دستیار'}>
      <div className="as-q-head">
        <h2 className="as-q-title" dir="auto">{question}</h2>
        {r.kind !== 'answer' && (
          <Tag tone={r.kind === 'extraction_fallback' ? 'warn' : 'uncertain'}>
            {r.kind === 'extraction_fallback'
              ? (isEn ? 'Search results (extraction failed)' : 'نتایج جست‌وجو (استخراج ناموفق)')
              : r.kind === 'no_evidence'
                ? (isEn ? 'Insufficient evidence' : 'شواهد کافی نیست')
                : (isEn ? 'Request rejected' : 'پاسخ رد شد')}
          </Tag>
        )}
      </div>

      {hasStructuredFacts
        ? <EvidenceStatements facts={r.facts!} citations={r.citations} cites={cites} isEn={isEn} />
        : <AnswerText text={displayAnswer} cites={cites} />}

      {r.kind !== 'answer' && r.limitations.length > 0 && (
        <div className="as-limits">
          <ul>{r.limitations.map((l, i) => <li key={i} className="prose-justify">{l}</li>)}</ul>
        </div>
      )}

      {plan && (planTerms.length > 0 || plan.date_from || plan.date_to) && (
        <details className="as-search-details" dir={isEn ? 'ltr' : 'rtl'}>
          <summary>{isEn ? 'Search details' : 'جزئیات جست‌وجو'}</summary>
          <div className="as-search-meta">
            {isEn ? 'Search scope: ' : 'دامنه جست‌وجو: '}
            {planTerms.length > 0 ? planTerms.join(isEn ? ', ' : '، ') : (isEn ? 'all keywords' : 'همه کلیدواژه‌ها')}
            {(plan.date_from || plan.date_to) && (isEn ? ` · Range: ${plan.date_from ?? '…'} to ${plan.date_to ?? 'now'}` : ` · بازه: ${plan.date_from ?? '…'} تا ${plan.date_to ?? 'اکنون'}`)}
            {r.skipped_extraction && (isEn
              ? (r.skip_reason === 'news_discovery_deterministic' ? ' · Direct news listing' : ' · Direct record listing')
              : (r.skip_reason === 'news_discovery_deterministic' ? ' · فهرست مستقیم خبرهای مرتبط' : ' · فهرست مستقیم رکوردها'))}
            {r.kind === 'extraction_fallback' ? (isEn ? ' · Retrieved with extraction fallback' : ' · بازیابی موفق با خطای استخراج مدل') : ''}
          </div>
        </details>
      )}

      {r.citations.length > 0 && (
        <div className="as-cites-section">
          <h3 className="as-cites-head">{isEn ? `Sources & citations (${fmt(r.citations.length)})` : `منابع و اسناد (${fmt(r.citations.length)})`}</h3>
          <ol className="as-evidence-list" aria-label={isEn ? 'Citations for this answer' : 'شواهد این پاسخ'}>
            {r.citations.map((c, i) => <CitationRow key={c.evidence_id} c={c} n={i + 1} isEn={isEn} />)}
          </ol>
        </div>
      )}
    </section>
  );
}

export function Assistant() {
  const { contentLang } = usePrefs();
  const isEn = contentLang === 'en';
  const errMap = isEn ? ERROR_EN : ERROR_FA;
  const statusMap = isEn ? STATUS_EN : STATUS_FA;
  const suggestions = isEn ? SUGGESTIONS_EN : SUGGESTIONS;
  const status = useApi<Status>('assistant/status');
  const history = useApi<HistoryResponse>('assistant/history?limit=40');
  const [text, setText] = useState('');
  const [activeId, setActiveId] = useState<string | null>(null);
  const [activeQuestion, setActiveQuestion] = useState<string | null>(null);
  const [activeResult, setActiveResult] = useState<Result | null>(null);
  const [pending, setPending] = useState<ReqView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadingItem, setLoadingItem] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(true);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const initializedRef = useRef(false);

  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  const loadHistoryItem = useCallback(async (item: HistoryItem) => {
    if (pending) return;
    setError(null);
    setLoadingItem(true);
    setActiveId(item.request_id);
    setActiveQuestion(item.question);
    try {
      const r = await fetch('/api/v1/assistant/requests/' + encodeURIComponent(item.request_id), {
        cache: 'no-store', headers: authHeaders(),
      });
      if (!r.ok) throw new Error('load_failed');
      const v: ReqView = await r.json();
      setActiveQuestion(v.question ?? item.question);
      setActiveResult(v.result ?? null);
      if (v.status === 'error') setError(errMap[v.error ?? ''] ?? (isEn ? 'Failed to generate answer.' : 'پاسخ ساخته نشد.'));
    } catch {
      setActiveResult(null);
      setError(isEn ? 'Failed to load stored answer.' : 'بارگذاری پاسخ ذخیره‌شده انجام نشد.');
    } finally {
      setLoadingItem(false);
    }
  }, [pending, errMap, isEn]);

  // Load the most recent question once on initial mount if nothing is active yet.
  useEffect(() => {
    if (initializedRef.current) return;
    const items = history.data?.items;
    if (items && items.length > 0 && !activeQuestion && !pending) {
      initializedRef.current = true;
      loadHistoryItem(items[0]);
    }
  }, [history.data, activeQuestion, pending, loadHistoryItem]);

  const poll = useCallback((rid: string, qText: string) => {
    fetch('/api/v1/assistant/requests/' + rid, { cache: 'no-store', headers: authHeaders() })
      .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
      .then((v: ReqView) => {
        setPending(v);
        if (TERMINAL.includes(v.status)) {
          if (v.result) {
            setActiveId(rid);
            setActiveQuestion(v.question ?? qText);
            setActiveResult(v.result);
          }
          if (v.status === 'error') setError(errMap[v.error ?? ''] ?? (isEn ? 'Failed to generate answer.' : 'پاسخ ساخته نشد.'));
          if (v.status === 'cancelled') setError(isEn ? 'Generation cancelled.' : 'تولید پاسخ متوقف شد.');
          setPending(null);
          history.reload();
          status.reload();
          return;
        }
        timer.current = setTimeout(() => poll(rid, qText), 1500);
      })
      .catch(() => { setPending(null); setError(isEn ? 'Lost connection to server.' : 'ارتباط با سرور قطع شد.'); });
  }, [history, status, errMap, isEn]);

  const ask = async (question: string) => {
    const q = question.trim();
    if (q.length < 2 || pending) return;
    initializedRef.current = true;
    setError(null);
    setActiveId(null);
    setActiveQuestion(q);
    setActiveResult(null);
    setText('');
    const r = await post<ReqView>('assistant/query', { question: q });
    if (!r.ok) {
      const d = typeof r.data.detail === 'string' ? r.data.detail : '';
      setError(errMap[d] ?? (isEn ? 'Request was not accepted.' : 'درخواست پذیرفته نشد.'));
      return;
    }
    setPending(r.data);
    timer.current = setTimeout(() => poll(r.data.request_id, q), 800);
  };

  const stop = async () => {
    if (!pending) return;
    await post<ReqView>(`assistant/requests/${pending.request_id}/cancel`, {});
  };

  const deleteHistoryItem = async (requestId: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (pending) return;
    const r = await post<{ deleted: boolean }>(`assistant/history/${encodeURIComponent(requestId)}`, null, 'DELETE');
    if (r.ok) {
      if (activeId === requestId) {
        setActiveId(null);
        setActiveQuestion(null);
        setActiveResult(null);
        setError(null);
      }
      history.reload();
    }
  };

  const st = status.data;
  const aiOff = !!st?.ai_state && st.ai_state !== 'enabled';
  const noApproved = !!st && !aiOff && ((st as unknown as { config_errors?: string[] }).config_errors || []).includes('no_approved_model_artifact');
  const offline = st ? !aiOff && !noApproved && !(st.ollama_reachable && st.model_found) : false;
  const disabled = aiOff || !st?.enabled || offline || noApproved;
  const historyItems = history.data?.items ?? [];

  return (
    <Shell>
      <PageHead
        eyebrow={isEn ? 'AI Assistant' : 'دستیار هوشمند'}
        title={isEn ? 'Defence Monitor AI Assistant' : 'دستیار هوشمند Defence Monitor'}
        lede={isEn
          ? 'Ask a question; answers are extracted strictly from stored news records with direct source citations.'
          : 'پرسش خود را بنویسید؛ پاسخ فقط از خبرهای ذخیره‌شده در همین سامانه استخراج می‌شود و هر ادعا به سند اصلی ارجاع دارد.'}
      />

      <div className="as-workspace">
        <main className="as-main">
          {aiOff && <p className="note as-disabled" role="status" data-testid="as-ai-off">{st?.message_fa || (isEn ? 'Local AI is temporarily disabled.' : 'قابلیت هوش مصنوعی محلی موقتاً غیرفعال است.')}</p>}
          {noApproved && <p className="note as-disabled" role="status" data-testid="as-disabled">{isEn ? 'Assistant is disabled: no approved model artifact.' : 'دستیار در این نسخه غیرفعال است: مدل تأییدشده ندارد.'}</p>}
          {offline && <p className="note as-offline" role="alert">{isEn ? 'Local model (Ollama) is unreachable. Stored questions remain readable.' : 'مدل محلی (Ollama) در دسترس نیست. پرسش‌های ذخیره‌شده همچنان قابل مشاهده‌اند.'}</p>}

          <form className="as-ask-box" onSubmit={(e) => { e.preventDefault(); ask(text); }}>
            <label htmlFor="as-q" className="sr-only">{isEn ? 'Question' : 'پرسش'}</label>
            <textarea
              id="as-q"
              value={text}
              onChange={(e) => setText(e.target.value)}
              maxLength={1000}
              rows={2}
              placeholder={isEn ? 'e.g. Which sources reported on Boeing PAC-3?' : 'مثلاً: کدام منابع درباره قرارداد PAC-3 بوئینگ گزارش داده‌اند؟'}
              disabled={disabled}
              onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ask(text); } }}
            />
            <div className="as-ask-bar">
              <span className="muted as-ask-hint">{isEn ? 'Ctrl+Enter to send' : 'Ctrl+Enter برای ارسال'}</span>
              {pending
                ? <button type="button" className="btn-ghost" onClick={stop} data-testid="as-stop"><Square size={14} />{isEn ? 'Stop' : 'توقف تولید پاسخ'}</button>
                : <button type="submit" className="btn-primary as-send-btn" disabled={disabled || text.trim().length < 2}><Send size={14} />{isEn ? 'Ask' : 'ارسال پرسش'}</button>}
            </div>
          </form>

          <div className="as-suggest" aria-label={isEn ? 'Suggested questions' : 'پرسش‌های آماده'}>
            {suggestions.map((s) => (
              <button key={s} type="button" className="btn-ghost" disabled={!!pending || disabled} onClick={() => ask(s)}>{s}</button>
            ))}
          </div>

          {pending && (
            <div className="as-pending-line" role="status" data-testid="as-pending">
              <span className="as-dot" aria-hidden="true" />
              <span>{statusMap[pending.status] ?? (isEn ? 'Processing' : 'در حال پردازش')}{pending.status === 'queued' && pending.queue_position > 0 ? (isEn ? ` · Position ${fmt(pending.queue_position)}` : ` · جایگاه ${fmt(pending.queue_position)}`) : ''}</span>
            </div>
          )}

          {error && <p className="note as-error" role="alert">{error}</p>}

          {loadingItem && <p className="muted">{isEn ? 'Loading stored answer…' : 'در حال بارگذاری پاسخ ذخیره‌شده…'}</p>}

          {!loadingItem && activeQuestion && activeResult && (
            <AnswerView question={activeQuestion} r={activeResult} isEn={isEn} />
          )}

          {!loadingItem && !pending && !activeResult && !error && (
            <Empty title={isEn ? 'Ask a question' : 'پرسشی بپرسید'}>
              {isEn ? 'Choose a suggested question above or type your own question.' : 'یکی از پرسش‌های آماده بالا را انتخاب کنید یا پرسش خود را بنویسید.'}
            </Empty>
          )}
        </main>

        <aside className="as-history" aria-label={isEn ? 'Question history' : 'تاریخچه پرسش‌ها'}>
          <div className="as-history-head">
            <h3><History size={15} aria-hidden="true" /> {isEn ? 'Question history' : 'تاریخچه پرسش‌ها'}</h3>
            <button
              type="button"
              className="btn-ghost as-history-toggle"
              aria-expanded={historyOpen}
              onClick={() => setHistoryOpen((v) => !v)}
            >
              {historyOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
            </button>
          </div>
          {historyOpen && (
            historyItems.length === 0 ? (
              <p className="muted as-history-empty">{isEn ? 'No questions yet.' : 'هنوز پرسشی ثبت نشده است.'}</p>
            ) : (
              <ul className="as-history-list">
                {historyItems.map((item) => (
                  <li key={item.request_id} className={activeId === item.request_id ? 'as-history-item is-active' : 'as-history-item'}>
                    <button
                      type="button"
                      className="as-history-btn"
                      onClick={() => loadHistoryItem(item)}
                      disabled={!!pending}
                    >
                      <span className="as-history-q" dir="auto">{item.question}</span>
                      <time className="as-history-time" dateTime={item.created_at}>{fmtDateTime(item.created_at)}</time>
                    </button>
                    <button
                      type="button"
                      className="as-history-del"
                      onClick={(e) => deleteHistoryItem(item.request_id, e)}
                      disabled={!!pending}
                      aria-label={isEn ? 'Delete from history' : 'حذف از تاریخچه'}
                      title={isEn ? 'Delete from history' : 'حذف از تاریخچه'}
                    >
                      <Trash2 size={13} />
                    </button>
                  </li>
                ))}
              </ul>
            )
          )}
        </aside>
      </div>
    </Shell>
  );
}
