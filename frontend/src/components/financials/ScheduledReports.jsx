import React, { useCallback, useEffect, useState } from 'react';
import {
  FileSpreadsheet, Download, Loader2, CalendarClock, Plus, Pencil, Trash2, Send, History, X,
} from 'lucide-react';
import { toast } from 'sonner';
import { apiFetch, API_BASE } from '../../api/client';
import { getAccessToken } from '../../services/auth';
import { useLanguage } from '../../contexts/LanguageContext';
import useHasPermission from '../../hooks/useHasPermission';
import ConfirmDialog from '../ui/ConfirmDialog';

// ─────────────────────────────────────────────────────────────────────────────
// ScheduledReports — Recomendación #11
//
// Informes financiero, de soporte o combinado en Excel y PDF: descarga
// inmediata, envío programado (semanal o mensual) por correo con los archivos
// adjuntos e historial. Consume /api/v1/reports/*.
// ─────────────────────────────────────────────────────────────────────────────

const BASE = '/api/v1/reports';
const TYPES = ['combined', 'financial', 'support'];
const PERIODS = ['previous_month', 'current_month', 'previous_week', 'last_7_days', 'last_30_days'];
const FORMATS = ['xlsx', 'pdf'];
const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6];

const STATUS_CHIP = {
  sent: 'bg-wellq-green/10 text-wellq-green',
  generated: 'bg-wellq-cyan/10 text-wellq-cyan',
  failed: 'bg-red-500/10 text-red-600 dark:text-red-400',
  skipped: 'bg-wellq-gray/10 text-wellq-gray',
};

const inputCls = 'w-full bg-wellq-gray/5 dark:bg-white/5 border border-wellq-gray/20 rounded-lg px-3 py-2 text-sm text-wellq-dark dark:text-white focus:outline-none focus:ring-2 focus:ring-wellq-cyan/40';
const labelCls = 'block text-[11px] font-bold uppercase tracking-wider text-wellq-gray mb-1';

const fmtDateTime = (value, locale) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString(locale === 'es' ? 'es-CL' : 'en-US', {
    day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  });
};

const EMPTY = {
  name: '', report_type: 'combined', formats: ['xlsx', 'pdf'], frequency: 'monthly',
  weekday: 0, day_of_month: 1, hour_local: 8, recipients: '', enabled: true,
};

const toForm = (s) => ({ ...s, recipients: (s.recipients ?? []).join(', ') });
const toPayload = (f) => ({
  ...f,
  weekday: Number(f.weekday),
  day_of_month: Number(f.day_of_month),
  hour_local: Number(f.hour_local),
  recipients: f.recipients.split(/[,;\s]+/).map((x) => x.trim()).filter(Boolean),
});

const ScheduleForm = ({ initial, onCancel, onSaved }) => {
  const { t } = useLanguage();
  const [form, setForm] = useState(initial ? toForm(initial) : EMPTY);
  const [saving, setSaving] = useState(false);
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const toggleFormat = (fmt) => set('formats', form.formats.includes(fmt) ? form.formats.filter((x) => x !== fmt) : [...form.formats, fmt]);

  const save = async () => {
    setSaving(true);
    try {
      await apiFetch(initial ? `${BASE}/schedules/${initial.id}` : `${BASE}/schedules`, {
        method: initial ? 'PUT' : 'POST', body: JSON.stringify(toPayload(form)),
      });
      toast.success(t('reports.scheduleSaved', { name: form.name }));
      onSaved();
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSaving(false);
    }
  };

  const valid = form.name.trim() && form.formats.length && form.recipients.trim();

  return (
    <div className="rounded-xl border border-wellq-gray/20 p-4 space-y-3">
      <div className="flex justify-between items-center">
        <p className="text-sm font-bold text-wellq-dark dark:text-white">{initial ? t('reports.editSchedule') : t('reports.newSchedule')}</p>
        <button type="button" onClick={onCancel} aria-label={t('reports.cancel')}><X size={16} className="text-wellq-gray" /></button>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <label><span className={labelCls}>{t('reports.name')}</span>
          <input className={inputCls} value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} /></label>
        <label><span className={labelCls}>{t('reports.type')}</span>
          <select className={inputCls} value={form.report_type} onChange={(e) => set('report_type', e.target.value)}>
            {TYPES.map((x) => <option key={x} value={x}>{t(`reports.type_${x}`)}</option>)}
          </select></label>
        <label><span className={labelCls}>{t('reports.frequency')}</span>
          <select className={inputCls} value={form.frequency} onChange={(e) => set('frequency', e.target.value)}>
            <option value="weekly">{t('reports.weekly')}</option>
            <option value="monthly">{t('reports.monthly')}</option>
          </select></label>
        {form.frequency === 'weekly' ? (
          <label><span className={labelCls}>{t('reports.weekday')}</span>
            <select className={inputCls} value={form.weekday} onChange={(e) => set('weekday', e.target.value)}>
              {WEEKDAYS.map((d) => <option key={d} value={d}>{t(`reports.wd_${d}`)}</option>)}
            </select></label>
        ) : (
          <label><span className={labelCls}>{t('reports.dayOfMonth')}</span>
            <select className={inputCls} value={form.day_of_month} onChange={(e) => set('day_of_month', e.target.value)}>
              {Array.from({ length: 28 }, (_, i) => i + 1).map((d) => <option key={d} value={d}>{d}</option>)}
            </select></label>
        )}
        <label><span className={labelCls}>{t('reports.hour')}</span>
          <select className={inputCls} value={form.hour_local} onChange={(e) => set('hour_local', e.target.value)}>
            {Array.from({ length: 24 }, (_, h) => h).map((h) => <option key={h} value={h}>{String(h).padStart(2, '0')}:00</option>)}
          </select></label>
        <div><span className={labelCls}>{t('reports.formats')}</span>
          <div className="flex gap-3 pt-2">
            {FORMATS.map((fmt) => (
              <label key={fmt} className="inline-flex items-center gap-1.5 text-xs text-wellq-dark dark:text-white">
                <input type="checkbox" className="accent-wellq-cyan" checked={form.formats.includes(fmt)} onChange={() => toggleFormat(fmt)} />
                {t(`reports.fmt_${fmt}`)}
              </label>
            ))}
          </div></div>
      </div>
      <label className="block"><span className={labelCls}>{t('reports.recipients')}</span>
        <input className={inputCls} value={form.recipients} placeholder="finanzas@empresa.cl, soporte@empresa.cl" onChange={(e) => set('recipients', e.target.value)} /></label>
      <label className="inline-flex items-center gap-2 text-xs text-wellq-dark dark:text-white">
        <input type="checkbox" className="accent-wellq-cyan" checked={form.enabled} onChange={(e) => set('enabled', e.target.checked)} />
        {t('reports.enabled')}
      </label>
      <p className="text-[11px] text-wellq-gray">{t('reports.periodHint')}</p>
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className="px-3 py-2 rounded-lg text-xs font-bold text-wellq-gray hover:bg-wellq-gray/10">{t('reports.cancel')}</button>
        <button type="button" onClick={save} disabled={!valid || saving} className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-bold bg-wellq-cyan text-wellq-black disabled:opacity-40">
          {saving && <Loader2 size={14} className="animate-spin" />} {t('reports.save')}
        </button>
      </div>
    </div>
  );
};

export const ScheduledReports = () => {
  const { t, locale } = useLanguage();
  const canViewBilling = useHasPermission('billing.view');
  const canViewTickets = useHasPermission('tickets.view');
  const canView = canViewBilling || canViewTickets;
  const canManage = useHasPermission('billing.edit');
  const [schedules, setSchedules] = useState([]);
  const [runs, setRuns] = useState([]);
  const [editing, setEditing] = useState(null);   // null | 'new' | schedule
  const [toDelete, setToDelete] = useState(null);
  const [download, setDownload] = useState({ report_type: 'combined', period: 'previous_month', format: 'pdf' });
  const [downloading, setDownloading] = useState(false);
  const [sendingId, setSendingId] = useState(null);

  const load = useCallback(async () => {
    try {
      const [s, r] = await Promise.all([apiFetch(`${BASE}/schedules`), apiFetch(`${BASE}/runs?limit=10`)]);
      setSchedules(s?.data ?? []);
      setRuns(r?.data ?? []);
    } catch {
      /* sin permisos o sin conexión: la tarjeta queda vacía */
    }
  }, []);

  useEffect(() => { if (canView) load(); }, [canView, load]);

  if (!canView) return null;

  const doDownload = async () => {
    setDownloading(true);
    try {
      const qs = new URLSearchParams(download).toString();
      const res = await fetch(`${API_BASE}${BASE}/download?${qs}`, {
        headers: { Authorization: `Bearer ${getAccessToken()}` },
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body?.detail || `HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const disposition = res.headers.get('Content-Disposition') || '';
      const name = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `informe.${download.format}`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      load();
    } catch (err) {
      toast.error(err.message || t('reports.downloadFailed'));
    } finally {
      setDownloading(false);
    }
  };

  const sendNow = async (s) => {
    setSendingId(s.id);
    try {
      const res = await apiFetch(`${BASE}/schedules/${s.id}/send`, { method: 'POST' });
      const status = res?.data?.status;
      if (status === 'sent') toast.success(t('reports.sentOk', { name: s.name }));
      else toast.warning(res?.data?.detail || t('reports.notSent'));
      load();
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSendingId(null);
    }
  };

  const remove = async () => {
    const s = toDelete;
    setToDelete(null);
    try {
      await apiFetch(`${BASE}/schedules/${s.id}`, { method: 'DELETE' });
      toast.success(t('reports.deleted', { name: s.name }));
      load();
    } catch (err) {
      toast.error(err.message);
    }
  };

  const whenText = (s) => (s.frequency === 'weekly'
    ? t('reports.whenWeekly', { day: t(`reports.wd_${s.weekday}`), hour: String(s.hour_local).padStart(2, '0') })
    : t('reports.whenMonthly', { day: s.day_of_month, hour: String(s.hour_local).padStart(2, '0') }));

  return (
    <div className="bg-white dark:bg-wellq-dark rounded-2xl p-6 shadow-sm border border-wellq-gray/20 dark:border-wellq-gray/30">
      <div className="flex items-start gap-3 mb-5">
        <div className="w-10 h-10 rounded-xl flex items-center justify-center bg-wellq-cyan/10 ring-1 ring-wellq-cyan/20">
          <FileSpreadsheet size={18} className="text-wellq-cyan" />
        </div>
        <div>
          <h3 className="font-bold text-wellq-dark dark:text-white text-base tracking-tight">{t('reports.title')}</h3>
          <p className="text-xs text-wellq-gray mt-0.5">{t('reports.subtitle')}</p>
        </div>
      </div>

      {/* Descarga inmediata */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-3 items-end pb-5 border-b border-wellq-gray/10 dark:border-white/5">
        <label><span className={labelCls}>{t('reports.type')}</span>
          <select className={inputCls} value={download.report_type} onChange={(e) => setDownload((d) => ({ ...d, report_type: e.target.value }))}>
            {TYPES.map((x) => <option key={x} value={x}>{t(`reports.type_${x}`)}</option>)}
          </select></label>
        <label><span className={labelCls}>{t('reports.period')}</span>
          <select className={inputCls} value={download.period} onChange={(e) => setDownload((d) => ({ ...d, period: e.target.value }))}>
            {PERIODS.map((x) => <option key={x} value={x}>{t(`reports.period_${x}`)}</option>)}
          </select></label>
        <label><span className={labelCls}>{t('reports.format')}</span>
          <select className={inputCls} value={download.format} onChange={(e) => setDownload((d) => ({ ...d, format: e.target.value }))}>
            {FORMATS.map((x) => <option key={x} value={x}>{t(`reports.fmt_${x}`)}</option>)}
          </select></label>
        <button type="button" onClick={doDownload} disabled={downloading}
          className="inline-flex justify-center items-center gap-2 px-3.5 py-2.5 rounded-lg text-xs font-bold bg-wellq-cyan text-wellq-black hover:opacity-90 disabled:opacity-50">
          {downloading ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
          {t('reports.download')}
        </button>
      </div>

      {/* Programados */}
      <div className="mt-5">
        <div className="flex items-center justify-between mb-3">
          <p className="text-xs font-bold uppercase tracking-wider text-wellq-gray flex items-center gap-2">
            <CalendarClock size={14} /> {t('reports.schedules')}
          </p>
          {canManage && !editing && (
            <button type="button" onClick={() => setEditing('new')} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold bg-wellq-gray/10 text-wellq-dark dark:text-white hover:bg-wellq-gray/20">
              <Plus size={13} /> {t('reports.newSchedule')}
            </button>
          )}
        </div>

        {editing && (
          <div className="mb-3">
            <ScheduleForm
              initial={editing === 'new' ? null : editing}
              onCancel={() => setEditing(null)}
              onSaved={() => { setEditing(null); load(); }}
            />
          </div>
        )}

        {schedules.length === 0 ? (
          <p className="text-xs text-wellq-gray py-3 text-center">{t('reports.noSchedules')}</p>
        ) : (
          <div className="space-y-2">
            {schedules.map((s) => (
              <div key={s.id} className="flex flex-wrap items-start justify-between gap-3 p-3 rounded-xl border border-wellq-gray/10 dark:border-white/5">
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-wellq-dark dark:text-white">
                    {s.name} {!s.enabled && <span className="ml-1 text-[10px] font-bold uppercase text-wellq-gray">({t('reports.paused')})</span>}
                  </p>
                  <p className="text-[11px] text-wellq-gray">
                    {t(`reports.type_${s.report_type}`)} · {s.formats.map((f) => t(`reports.fmt_${f}`)).join(' + ')} · {whenText(s)}
                  </p>
                  <p className="text-[11px] text-wellq-gray truncate">{t('reports.to')}: {s.recipients.join(', ')}</p>
                  <p className="text-[11px] text-wellq-gray">
                    {t('reports.next')}: {s.enabled ? fmtDateTime(s.next_run_at, locale) : '—'}
                    {s.last_run_at && ` · ${t('reports.last')}: ${fmtDateTime(s.last_run_at, locale)}`}
                    {s.last_status && <span className={`ml-1.5 px-1.5 py-0.5 rounded text-[9px] font-bold uppercase ${STATUS_CHIP[s.last_status] ?? STATUS_CHIP.skipped}`}>{t(`reports.st_${s.last_status}`)}</span>}
                  </p>
                </div>
                {canManage && (
                  <div className="flex gap-1 shrink-0">
                    <button type="button" onClick={() => sendNow(s)} disabled={sendingId === s.id} aria-label={t('reports.sendNow')} title={t('reports.sendNow')} className="p-1.5 rounded hover:bg-wellq-cyan/10 disabled:opacity-40">
                      {sendingId === s.id ? <Loader2 size={14} className="animate-spin text-wellq-cyan" /> : <Send size={14} className="text-wellq-cyan" />}
                    </button>
                    <button type="button" onClick={() => setEditing(s)} aria-label={t('reports.edit')} className="p-1.5 rounded hover:bg-wellq-gray/10"><Pencil size={14} className="text-wellq-gray" /></button>
                    <button type="button" onClick={() => setToDelete(s)} aria-label={t('reports.delete')} className="p-1.5 rounded hover:bg-red-500/10"><Trash2 size={14} className="text-red-500" /></button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Historial */}
      <div className="mt-5 pt-4 border-t border-wellq-gray/10 dark:border-white/5">
        <p className="text-xs font-bold uppercase tracking-wider text-wellq-gray flex items-center gap-2 mb-2">
          <History size={14} /> {t('reports.history')}
        </p>
        {runs.length === 0 ? (
          <p className="text-xs text-wellq-gray py-2 text-center">{t('reports.noRuns')}</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left text-[10px] uppercase tracking-wider text-wellq-gray">
                  <th className="py-1.5 pr-3">{t('reports.colDate')}</th>
                  <th className="py-1.5 pr-3">{t('reports.type')}</th>
                  <th className="py-1.5 pr-3">{t('reports.colTrigger')}</th>
                  <th className="py-1.5 pr-3">{t('reports.colStatus')}</th>
                  <th className="py-1.5">{t('reports.colDetail')}</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id} className="border-t border-wellq-gray/5 dark:border-white/5">
                    <td className="py-1.5 pr-3 whitespace-nowrap text-wellq-dark dark:text-white/80">{fmtDateTime(r.created_at, locale)}</td>
                    <td className="py-1.5 pr-3 text-wellq-gray">{t(`reports.type_${r.report_type}`)}</td>
                    <td className="py-1.5 pr-3 text-wellq-gray">{t(`reports.trigger_${r.trigger}`)}</td>
                    <td className="py-1.5 pr-3"><span className={`px-1.5 py-0.5 rounded text-[10px] font-bold uppercase ${STATUS_CHIP[r.status] ?? STATUS_CHIP.skipped}`}>{t(`reports.st_${r.status}`)}</span></td>
                    <td className="py-1.5 text-wellq-gray truncate max-w-[260px]">{r.detail ?? r.created_by ?? ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <ConfirmDialog
        open={!!toDelete}
        title={t('reports.deleteTitle')}
        message={t('reports.deleteMsg', { name: toDelete?.name ?? '' })}
        onConfirm={remove}
        onCancel={() => setToDelete(null)}
      />
    </div>
  );
};

export default ScheduledReports;
