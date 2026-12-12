'use client';

import { useState } from 'react';
import {
  UserPlus,
  ShieldAlert,
  Activity,
  Users,
  RefreshCw,
  Eye,
  EyeOff,
  KeyRound,
  PauseCircle,
  PlayCircle,
  Trash2,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { Shell } from '../design/Shell';
import { useApi } from '../design/useApi';
import { usePrefs } from '../design/prefs';
import { useAuth } from '../auth/AuthContext';
import { PageHead, Tag, Empty } from '../design/ui';
import { fmtDateTime } from '../design/format';

interface UserSummary {
  id: number;
  username: string;
  name: string;
  role: string;
  department: string;
  clearance_level: string;
  avatar?: string | null;
  badge_color?: string | null;
  status: 'active' | 'suspended' | 'deleted';
  suspended_at?: string | null;
  suspended_by?: string | null;
  created_at?: string | null;
  last_login?: string | null;
}

interface ActivityLog {
  id: number;
  user_id: number | null;
  username: string;
  event_type: string;
  granularity: string;
  method: string | null;
  path: string | null;
  status_code: number | null;
  ip_address: string | null;
  user_agent: string | null;
  detail: Record<string, unknown> | null;
  created_at: string;
}

interface ActivityResponse {
  logs: ActivityLog[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  sort_dir: 'asc' | 'desc';
  granularity: 'auth' | 'standard' | 'detailed';
}

type Granularity = 'auth' | 'standard' | 'detailed';

function eventTone(eventType: string): 'ok' | 'warn' | 'error' | 'brand' | 'info' | 'neutral' {
  if (eventType === 'login' || eventType === 'user_reactivated') return 'ok';
  if (eventType === 'logout') return 'info';
  if (eventType === 'login_failed' || eventType === 'user_deleted') return 'error';
  if (eventType === 'user_created' || eventType === 'password_changed') return 'brand';
  if (eventType === 'api_write' || eventType === 'user_suspended') return 'warn';
  return 'neutral';
}

function authHeaders(json = true): Record<string, string> {
  const h: Record<string, string> = {};
  if (json) h['Content-Type'] = 'application/json';
  if (typeof window !== 'undefined') {
    const token = localStorage.getItem('iran_monitor_auth_token');
    if (token) h['x-im-token'] = token;
  }
  return h;
}

export function UserManagement() {
  const { contentLang } = usePrefs();
  const { user } = useAuth();
  const isEn = contentLang === 'en';
  const isAdmin = user?.username === 'admin';

  // Activity log filters & pagination
  const [granularity, setGranularity] = useState<Granularity>('auth');
  const [filterUser, setFilterUser] = useState<string>('');
  const [page, setPage] = useState<number>(1);
  const [pageSize, setPageSize] = useState<number>(25);
  const [sortDir, setSortDir] = useState<'desc' | 'asc'>('desc');

  const usersQ = useApi<UserSummary[]>(isAdmin ? 'auth/users/summary' : null, [isAdmin]);
  const activityPath = isAdmin
    ? `auth/activity?granularity=${granularity}&page=${page}&page_size=${pageSize}&sort_dir=${sortDir}${filterUser ? `&username=${encodeURIComponent(filterUser)}` : ''}`
    : null;
  const activityQ = useApi<ActivityResponse>(activityPath, [isAdmin, granularity, filterUser, page, pageSize, sortDir]);

  // Create user form state
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [name, setName] = useState('');
  const [role, setRole] = useState('');
  const [department, setDepartment] = useState('');
  const [clearanceLevel, setClearanceLevel] = useState('Level 3 (Confidential)');
  const [badgeColor, setBadgeColor] = useState('emerald');
  const [avatar, setAvatar] = useState('👤');
  const [submitting, setSubmitting] = useState(false);
  const [formMsg, setFormMsg] = useState<{ type: 'ok' | 'error'; text: string } | null>(null);

  // Change password form state
  const [pwTargetUser, setPwTargetUser] = useState('admin');
  const [newPassword, setNewPassword] = useState('');
  const [showNewPassword, setShowNewPassword] = useState(false);
  const [pwSubmitting, setPwSubmitting] = useState(false);
  const [pwMsg, setPwMsg] = useState<{ type: 'ok' | 'error'; text: string } | null>(null);

  // User lifecycle action state
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [userActionMsg, setUserActionMsg] = useState<{ type: 'ok' | 'error'; text: string } | null>(null);

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormMsg(null);
    setSubmitting(true);
    try {
      const res = await fetch('/api/v1/auth/users', {
        method: 'POST',
        headers: authHeaders(true),
        body: JSON.stringify({
          username,
          password,
          name,
          role,
          department,
          clearance_level: clearanceLevel,
          badge_color: badgeColor,
          avatar,
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        setFormMsg({
          type: 'error',
          text: data.detail || (isEn ? 'Failed to create user.' : 'ایجاد کاربر ناموفق بود.'),
        });
      } else {
        setFormMsg({
          type: 'ok',
          text: isEn
            ? `User "${data.user.username}" created successfully.`
            : `کاربر «${data.user.username}» با موفقیت ایجاد شد.`,
        });
        setUsername('');
        setPassword('');
        setName('');
        setRole('');
        setDepartment('');
        usersQ.reload();
        activityQ.reload();
      }
    } catch {
      setFormMsg({
        type: 'error',
        text: isEn ? 'Network error while creating user.' : 'خطای شبکه هنگام ایجاد کاربر.',
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwMsg(null);
    setPwSubmitting(true);
    try {
      const res = await fetch('/api/v1/auth/users/password', {
        method: 'POST',
        headers: authHeaders(true),
        body: JSON.stringify({
          username: pwTargetUser,
          new_password: newPassword,
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        setPwMsg({
          type: 'error',
          text: data.detail || (isEn ? 'Failed to change password.' : 'تغییر رمز عبور ناموفق بود.'),
        });
      } else {
        setPwMsg({
          type: 'ok',
          text: isEn
            ? `Password updated for "${data.username}".`
            : `رمز عبور برای «${data.username}» با موفقیت تغییر یافت.`,
        });
        setNewPassword('');
        activityQ.reload();
      }
    } catch {
      setPwMsg({
        type: 'error',
        text: isEn ? 'Network error while changing password.' : 'خطای شبکه هنگام تغییر رمز عبور.',
      });
    } finally {
      setPwSubmitting(false);
    }
  };

  const handleUserLifecycle = async (targetUsername: string, action: 'suspend' | 'reactivate' | 'delete') => {
    if (action === 'delete') {
      const confirmed = window.confirm(
        isEn
          ? `Are you sure you want to delete user "${targetUsername}"? Their sessions will be revoked and they will no longer be able to log in, while all historical audit logs will be preserved.`
          : `آیا از حذف کاربر «${targetUsername}» مطمئن هستید؟ تمام نشست‌های فعال کاربر لغو شده و امکان ورود مجدد نخواهد داشت، اما سوابق ممیزی حفظ می‌شوند.`
      );
      if (!confirmed) return;
    }

    setUserActionMsg(null);
    setActionBusy(targetUsername);
    try {
      const url =
        action === 'delete'
          ? `/api/v1/auth/users/${encodeURIComponent(targetUsername)}`
          : `/api/v1/auth/users/${encodeURIComponent(targetUsername)}/${action}`;
      const res = await fetch(url, {
        method: action === 'delete' ? 'DELETE' : 'POST',
        headers: authHeaders(true),
        body: action === 'delete' ? '{}' : '{}',
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        setUserActionMsg({
          type: 'error',
          text: data.detail || (isEn ? 'Action failed.' : 'عملیات ناموفق بود.'),
        });
      } else {
        const msg =
          action === 'suspend'
            ? isEn
              ? `User "${targetUsername}" suspended and sessions revoked.`
              : `کاربر «${targetUsername}» تعلیق شد و نشست‌های فعال آن لغو گردید.`
            : action === 'reactivate'
              ? isEn
                ? `User "${targetUsername}" reactivated.`
                : `کاربر «${targetUsername}» دوباره فعال شد.`
              : isEn
                ? `User "${targetUsername}" deleted (audit history preserved).`
                : `کاربر «${targetUsername}» حذف شد (سوابق ممیزی حفظ گردید).`;
        setUserActionMsg({ type: 'ok', text: msg });
        usersQ.reload();
        activityQ.reload();
      }
    } catch {
      setUserActionMsg({
        type: 'error',
        text: isEn ? 'Network error while updating user.' : 'خطای شبکه هنگام به‌روزرسانی کاربر.',
      });
    } finally {
      setActionBusy(null);
    }
  };

  if (!isAdmin) {
    return (
      <Shell title={isEn ? 'User Management' : 'مدیریت کاربران'}>
        <PageHead
          eyebrow={isEn ? 'ADMINISTRATION' : 'مدیریت سامانه'}
          title={isEn ? 'User Management' : 'مدیریت کاربران'}
        />
        <div className="panel" style={{ padding: '24px', display: 'flex', alignItems: 'center', gap: '12px' }}>
          <ShieldAlert size={24} color="#ef5a4f" />
          <div>
            <strong>{isEn ? 'Administrator Access Required' : 'نیاز به دسترسی مدیر ارشد'}</strong>
            <p style={{ margin: '4px 0 0', color: 'var(--ink-muted)' }}>
              {isEn
                ? 'Only the admin account can create users and inspect user activity logs.'
                : 'تنها حساب مدیر ارشد (admin) مجاز به ایجاد کاربر و مشاهده گزارش فعالیت کاربران است.'}
            </p>
          </div>
        </div>
      </Shell>
    );
  }

  const inputStyle: React.CSSProperties = {
    width: '100%',
    padding: '8px 10px',
    borderRadius: '6px',
    border: '1px solid var(--line)',
    background: 'var(--bg-elev)',
    color: 'var(--ink)',
    fontSize: '13px',
    boxSizing: 'border-box',
  };

  const passwordInputStyle: React.CSSProperties = {
    ...inputStyle,
    padding: '8px 38px 8px 10px',
  };

  const eyeBtnStyle: React.CSSProperties = {
    position: 'absolute',
    right: '8px',
    top: '50%',
    transform: 'translateY(-50%)',
    background: 'none',
    border: 'none',
    color: 'var(--ink-muted)',
    cursor: 'pointer',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    padding: '4px',
  };

  const totalPages = activityQ.data?.total_pages ?? 1;
  const currentPage = activityQ.data?.page ?? page;

  return (
    <Shell wide title={isEn ? 'User Management' : 'مدیریت کاربران'}>
      <PageHead
        eyebrow={isEn ? 'ADMINISTRATION' : 'مدیریت سامانه'}
        title={isEn ? 'User Management' : 'مدیریت کاربران'}
        lede={
          isEn
            ? 'Provision institutional analyst accounts, manage account lifecycle, and audit user activity.'
            : 'ایجاد حساب‌های کاربری سازمانی، مدیریت وضعیت کاربران و پایش فعالیت‌ها.'
        }
      />

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))', gap: '20px', marginBottom: '24px' }}>
        {/* Create User Panel */}
        <section className="panel" style={{ padding: '20px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '16px' }}>
            <UserPlus size={18} />
            <h2 style={{ margin: 0, fontSize: '16px' }}>
              {isEn ? 'Add New User' : 'افزودن کاربر جدید'}
            </h2>
          </div>

          {formMsg && (
            <div
              role="status"
              style={{
                padding: '10px 12px',
                borderRadius: '6px',
                marginBottom: '14px',
                fontSize: '13px',
                background: formMsg.type === 'ok' ? 'rgba(16, 185, 129, 0.12)' : 'rgba(239, 90, 79, 0.12)',
                border: `1px solid ${formMsg.type === 'ok' ? '#10b981' : '#ef5a4f'}`,
                color: formMsg.type === 'ok' ? '#34d399' : '#f87171',
              }}
            >
              {formMsg.text}
            </div>
          )}

          <form onSubmit={handleCreateUser} style={{ display: 'grid', gap: '12px' }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px' }}>
              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Username *' : 'نام کاربری *'}</span>
                <input
                  required
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="j.doe"
                  style={inputStyle}
                  dir="ltr"
                />
              </label>

              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Password (min 8 chars) *' : 'رمز عبور (حداقل ۸ کاراکتر) *'}</span>
                <div style={{ position: 'relative' }} dir="ltr">
                  <input
                    required
                    type={showPassword ? 'text' : 'password'}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    minLength={8}
                    style={passwordInputStyle}
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword(!showPassword)}
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                    style={eyeBtnStyle}
                  >
                    {showPassword ? <EyeOff size={15} /> : <Eye size={15} />}
                  </button>
                </div>
              </label>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px' }}>
              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Full Name *' : 'نام و نام خانوادگی *'}</span>
                <input
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  style={inputStyle}
                />
              </label>

              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Role / Title *' : 'سمت / نقش *'}</span>
                <input
                  required
                  value={role}
                  onChange={(e) => setRole(e.target.value)}
                  placeholder="Defense Analyst"
                  style={inputStyle}
                />
              </label>
            </div>

            <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
              <span>{isEn ? 'Department *' : 'دپارتمان / واحد *'}</span>
              <input
                required
                value={department}
                onChange={(e) => setDepartment(e.target.value)}
                style={inputStyle}
              />
            </label>

            <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1fr', gap: '10px' }}>
              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Clearance Level' : 'سطح دسترسی'}</span>
                <select value={clearanceLevel} onChange={(e) => setClearanceLevel(e.target.value)} style={inputStyle}>
                  <option value="Level 5 (Top Secret)">Level 5 (Top Secret)</option>
                  <option value="Level 4 (Secret)">Level 4 (Secret)</option>
                  <option value="Level 3 (Confidential)">Level 3 (Confidential)</option>
                </select>
              </label>

              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Badge' : 'رنگ نشان'}</span>
                <select value={badgeColor} onChange={(e) => setBadgeColor(e.target.value)} style={inputStyle}>
                  <option value="amber">amber</option>
                  <option value="emerald">emerald</option>
                  <option value="sky">sky</option>
                </select>
              </label>

              <label style={{ display: 'grid', gap: '4px', fontSize: '12px' }}>
                <span>{isEn ? 'Avatar' : 'آواتار'}</span>
                <input
                  value={avatar}
                  onChange={(e) => setAvatar(e.target.value)}
                  style={{ ...inputStyle, textAlign: 'center' }}
                  maxLength={4}
                />
              </label>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="btn btn-primary"
              style={{ justifySelf: 'start', padding: '8px 18px', cursor: 'pointer' }}
            >
              {submitting
                ? (isEn ? 'Creating…' : 'در حال ایجاد…')
                : (isEn ? 'Create User' : 'ایجاد کاربر')}
            </button>
          </form>
        </section>

        {/* Registered Users Directory */}
        <section className="panel" style={{ padding: '20px', overflow: 'hidden' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '14px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Users size={18} />
              <h2 style={{ margin: 0, fontSize: '16px' }}>
                {isEn ? 'Registered Users' : 'فهرست کاربران ثبت‌شده'}
                {usersQ.data ? ` (${usersQ.data.length})` : ''}
              </h2>
            </div>
            <button type="button" className="btn" onClick={() => usersQ.reload()} title={isEn ? 'Refresh' : 'بروزرسانی'}>
              <RefreshCw size={14} />
            </button>
          </div>

          {userActionMsg && (
            <div
              role="status"
              style={{
                padding: '8px 12px',
                borderRadius: '6px',
                marginBottom: '12px',
                fontSize: '12.5px',
                background: userActionMsg.type === 'ok' ? 'rgba(16, 185, 129, 0.12)' : 'rgba(239, 90, 79, 0.12)',
                border: `1px solid ${userActionMsg.type === 'ok' ? '#10b981' : '#ef5a4f'}`,
                color: userActionMsg.type === 'ok' ? '#34d399' : '#f87171',
              }}
            >
              {userActionMsg.text}
            </div>
          )}

          <div style={{ maxHeight: '340px', overflowY: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12.5px' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--line)', textAlign: 'start', color: 'var(--ink-muted)' }}>
                  <th style={{ padding: '6px 8px' }}>{isEn ? 'User' : 'کاربر'}</th>
                  <th style={{ padding: '6px 8px' }}>{isEn ? 'Status' : 'وضعیت'}</th>
                  <th style={{ padding: '6px 8px' }}>{isEn ? 'Clearance' : 'سطح'}</th>
                  <th style={{ padding: '6px 8px' }}>{isEn ? 'Last Login' : 'آخرین ورود'}</th>
                  <th style={{ padding: '6px 8px' }}>{isEn ? 'Actions' : 'عملیات'}</th>
                </tr>
              </thead>
              <tbody>
                {usersQ.data?.map((u) => {
                  const isMainAdmin = u.username === 'admin';
                  const isSuspended = u.status === 'suspended';
                  const busy = actionBusy === u.username;
                  return (
                    <tr key={u.id} style={{ borderBottom: '1px solid var(--line-soft, rgba(255,255,255,0.06))' }}>
                      <td style={{ padding: '7px 8px' }}>
                        <div style={{ fontWeight: 600 }}>{u.avatar || '👤'} {u.username}</div>
                        <div style={{ fontSize: '11px', color: 'var(--ink-muted)' }}>{u.name} · {u.role}</div>
                      </td>
                      <td style={{ padding: '7px 8px' }}>
                        <Tag tone={isSuspended ? 'warn' : 'ok'}>
                          {isSuspended ? (isEn ? 'suspended' : 'تعلیق') : (isEn ? 'active' : 'فعال')}
                        </Tag>
                      </td>
                      <td style={{ padding: '7px 8px' }}>
                        <Tag tone={u.clearance_level.includes('5') ? 'warn' : u.clearance_level.includes('4') ? 'ok' : 'info'}>
                          {u.clearance_level}
                        </Tag>
                      </td>
                      <td style={{ padding: '7px 8px', fontSize: '11.5px', color: 'var(--ink-muted)' }}>
                        {u.last_login ? fmtDateTime(u.last_login) : (isEn ? 'Never' : 'هرگز')}
                      </td>
                      <td style={{ padding: '7px 8px' }}>
                        {isMainAdmin ? (
                          <Tag tone="neutral">{isEn ? 'Protected' : 'محافظت‌شده'}</Tag>
                        ) : (
                          <div style={{ display: 'inline-flex', gap: '6px', flexWrap: 'wrap' }}>
                            <button
                              type="button"
                              className="btn"
                              disabled={busy}
                              style={{ fontSize: '11px', padding: '4px 8px', cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                              onClick={() => handleUserLifecycle(u.username, isSuspended ? 'reactivate' : 'suspend')}
                            >
                              {isSuspended ? <PlayCircle size={13} /> : <PauseCircle size={13} />}
                              <span>{isSuspended ? (isEn ? 'Reactivate' : 'فعال‌سازی') : (isEn ? 'Suspend' : 'تعلیق')}</span>
                            </button>
                            <button
                              type="button"
                              className="btn"
                              disabled={busy}
                              style={{
                                fontSize: '11px',
                                padding: '4px 8px',
                                cursor: 'pointer',
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px',
                                color: '#f87171',
                                borderColor: 'rgba(239, 90, 79, 0.35)',
                              }}
                              onClick={() => handleUserLifecycle(u.username, 'delete')}
                            >
                              <Trash2 size={13} />
                              <span>{isEn ? 'Delete' : 'حذف'}</span>
                            </button>
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* Change Password Panel */}
      <section className="panel" style={{ padding: '20px', marginBottom: '24px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '14px' }}>
          <KeyRound size={18} />
          <h2 style={{ margin: 0, fontSize: '16px' }}>
            {isEn ? 'Change User Password' : 'تغییر رمز عبور کاربر'}
          </h2>
        </div>

        {pwMsg && (
          <div
            role="status"
            style={{
              padding: '10px 12px',
              borderRadius: '6px',
              marginBottom: '14px',
              fontSize: '13px',
              background: pwMsg.type === 'ok' ? 'rgba(16, 185, 129, 0.12)' : 'rgba(239, 90, 79, 0.12)',
              border: `1px solid ${pwMsg.type === 'ok' ? '#10b981' : '#ef5a4f'}`,
              color: pwMsg.type === 'ok' ? '#34d399' : '#f87171',
            }}
          >
            {pwMsg.text}
          </div>
        )}

        <form onSubmit={handleChangePassword} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: '12px' }}>
          <label style={{ display: 'grid', gap: '4px', fontSize: '12px', minWidth: '200px' }}>
            <span>{isEn ? 'Target User *' : 'کاربر هدف *'}</span>
            <select
              value={pwTargetUser}
              onChange={(e) => setPwTargetUser(e.target.value)}
              style={inputStyle}
              dir="ltr"
            >
              {usersQ.data?.length ? (
                usersQ.data.map((u) => (
                  <option key={u.id} value={u.username}>
                    {u.username} ({u.role})
                  </option>
                ))
              ) : (
                <option value="admin">admin</option>
              )}
            </select>
          </label>

          <label style={{ display: 'grid', gap: '4px', fontSize: '12px', minWidth: '260px', flex: '1 1 260px', maxWidth: '380px' }}>
            <span>{isEn ? 'New Password (min 8 chars) *' : 'رمز عبور جدید (حداقل ۸ کاراکتر) *'}</span>
            <div style={{ position: 'relative' }} dir="ltr">
              <input
                required
                type={showNewPassword ? 'text' : 'password'}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                minLength={8}
                style={passwordInputStyle}
              />
              <button
                type="button"
                onClick={() => setShowNewPassword(!showNewPassword)}
                aria-label={showNewPassword ? 'Hide password' : 'Show password'}
                style={eyeBtnStyle}
              >
                {showNewPassword ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            </div>
          </label>

          <button
            type="submit"
            disabled={pwSubmitting}
            className="btn btn-primary"
            style={{ padding: '8px 18px', cursor: 'pointer' }}
          >
            {pwSubmitting
              ? (isEn ? 'Updating…' : 'در حال ثبت…')
              : (isEn ? 'Update Password' : 'تغییر رمز عبور')}
          </button>
        </form>
      </section>

      {/* User Activity Log Panel */}
      <section className="panel" style={{ padding: '20px' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '12px', marginBottom: '16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Activity size={18} />
            <h2 style={{ margin: 0, fontSize: '16px' }}>
              {isEn ? 'User Activity Log' : 'گزارش فعالیت کاربران'}
              {activityQ.data ? ` (${activityQ.data.total})` : ''}
            </h2>
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px' }}>
            {/* Granularity Selector */}
            <div role="group" aria-label={isEn ? 'Activity granularity' : 'سطح دقت گزارش'} style={{ display: 'inline-flex', gap: '4px' }}>
              {(
                [
                  { id: 'auth', fa: 'عمومی (ورود و خروج)', en: 'General (Logins & Logouts)' },
                  { id: 'standard', fa: 'استاندارد (احراز هویت و تغییرات)', en: 'Standard (Auth, Admin & Writes)' },
                  { id: 'detailed', fa: 'دقیق (همه درخواست‌ها)', en: 'Detailed (All API Activity)' },
                ] as const
              ).map((g) => (
                <button
                  key={g.id}
                  type="button"
                  onClick={() => {
                    setGranularity(g.id);
                    setPage(1);
                  }}
                  className={granularity === g.id ? 'btn btn-primary' : 'btn'}
                  style={{ fontSize: '12px', padding: '5px 10px', cursor: 'pointer' }}
                >
                  {isEn ? g.en : g.fa}
                </button>
              ))}
            </div>

            <select
              value={filterUser}
              onChange={(e) => {
                setFilterUser(e.target.value);
                setPage(1);
              }}
              aria-label={isEn ? 'Filter by username' : 'فیلتر بر اساس نام کاربری'}
              style={{ ...inputStyle, width: 'auto', minWidth: '140px', padding: '5px 10px' }}
            >
              <option value="">{isEn ? 'All users' : 'همه کاربران'}</option>
              {usersQ.data?.map((u) => (
                <option key={u.id} value={u.username}>{u.username}</option>
              ))}
            </select>

            <select
              value={sortDir}
              onChange={(e) => {
                setSortDir(e.target.value as 'asc' | 'desc');
                setPage(1);
              }}
              aria-label={isEn ? 'Sort order' : 'ترتیب زمانی'}
              style={{ ...inputStyle, width: 'auto', minWidth: '110px', padding: '5px 10px' }}
            >
              <option value="desc">{isEn ? 'Newest first' : 'جدیدترین'}</option>
              <option value="asc">{isEn ? 'Oldest first' : 'قدیمی‌ترین'}</option>
            </select>

            <select
              value={pageSize}
              onChange={(e) => {
                setPageSize(Number(e.target.value));
                setPage(1);
              }}
              aria-label={isEn ? 'Rows per page' : 'تعداد در صفحه'}
              style={{ ...inputStyle, width: 'auto', minWidth: '90px', padding: '5px 10px' }}
            >
              <option value={10}>10 / {isEn ? 'page' : 'صفحه'}</option>
              <option value={25}>25 / {isEn ? 'page' : 'صفحه'}</option>
              <option value={50}>50 / {isEn ? 'page' : 'صفحه'}</option>
              <option value={100}>100 / {isEn ? 'page' : 'صفحه'}</option>
            </select>

            <button type="button" className="btn" onClick={() => activityQ.reload()} title={isEn ? 'Refresh' : 'بروزرسانی'}>
              <RefreshCw size={14} />
            </button>
          </div>
        </div>

        {activityQ.data && activityQ.data.logs.length === 0 ? (
          <Empty title={isEn ? 'No activity recorded for this filter yet.' : 'هنوز فعالیتی برای این فیلتر ثبت نشده است.'} />
        ) : (
          <>
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12.5px' }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid var(--line)', textAlign: 'start', color: 'var(--ink-muted)' }}>
                    <th style={{ padding: '8px' }}>{isEn ? 'Time' : 'زمان'}</th>
                    <th style={{ padding: '8px' }}>{isEn ? 'Username' : 'کاربر'}</th>
                    <th style={{ padding: '8px' }}>{isEn ? 'Event' : 'رویداد'}</th>
                    <th style={{ padding: '8px' }}>{isEn ? 'Method / Path' : 'مسیر'}</th>
                    <th style={{ padding: '8px' }}>{isEn ? 'Status' : 'وضعیت'}</th>
                    <th style={{ padding: '8px' }}>{isEn ? 'IP' : 'نشانی IP'}</th>
                  </tr>
                </thead>
                <tbody>
                  {activityQ.data?.logs.map((log) => (
                    <tr key={log.id} style={{ borderBottom: '1px solid var(--line-soft, rgba(255,255,255,0.06))' }}>
                      <td style={{ padding: '7px 8px', whiteSpace: 'nowrap', color: 'var(--ink-muted)' }}>
                        {fmtDateTime(log.created_at)}
                      </td>
                      <td style={{ padding: '7px 8px', fontWeight: 600 }} dir="ltr">{log.username}</td>
                      <td style={{ padding: '7px 8px' }}>
                        <Tag tone={eventTone(log.event_type)}>{log.event_type}</Tag>
                      </td>
                      <td style={{ padding: '7px 8px', fontFamily: 'monospace', fontSize: '11.5px' }} dir="ltr">
                        {log.method ? `${log.method} ${log.path || ''}` : (log.path || '—')}
                        {log.detail && Object.keys(log.detail).length > 0 && (
                          <span style={{ color: 'var(--ink-muted)', marginInlineStart: '8px' }}>
                            {JSON.stringify(log.detail)}
                          </span>
                        )}
                      </td>
                      <td style={{ padding: '7px 8px' }}>{log.status_code ?? '—'}</td>
                      <td style={{ padding: '7px 8px', color: 'var(--ink-muted)' }} dir="ltr">{log.ip_address || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Pagination Footer */}
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '12px',
                marginTop: '14px',
                paddingTop: '12px',
                borderTop: '1px solid var(--line-soft, rgba(255,255,255,0.08))',
                fontSize: '12.5px',
                color: 'var(--ink-muted)',
              }}
            >
              <span>
                {isEn
                  ? `Page ${currentPage} of ${totalPages} · ${activityQ.data?.total ?? 0} total records`
                  : `صفحه ${currentPage} از ${totalPages} · مجموع ${activityQ.data?.total ?? 0} رکورد`}
              </span>
              <div style={{ display: 'inline-flex', gap: '8px' }}>
                <button
                  type="button"
                  className="btn"
                  disabled={currentPage <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', padding: '5px 10px', cursor: currentPage <= 1 ? 'not-allowed' : 'pointer' }}
                >
                  <ChevronRight size={14} />
                  <span>{isEn ? 'Previous' : 'قبلی'}</span>
                </button>
                <button
                  type="button"
                  className="btn"
                  disabled={currentPage >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', padding: '5px 10px', cursor: currentPage >= totalPages ? 'not-allowed' : 'pointer' }}
                >
                  <span>{isEn ? 'Next' : 'بعدی'}</span>
                  <ChevronLeft size={14} />
                </button>
              </div>
            </div>
          </>
        )}
      </section>
    </Shell>
  );
}
