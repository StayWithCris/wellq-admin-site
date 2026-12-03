import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { motion } from 'framer-motion';
import {
  Megaphone, Send, Loader2, FileText, History, Eye, Users, Pencil, Trash2, Plus,
  ChevronDown, ChevronUp, X,
} from 'lucide-react';
import { toast } from 'sonner';
import { apiFetch } from '../../api/client';
import { useLanguage } from '../../contexts/LanguageContext';
import useHasPermission from '../../hooks/useHasPermission';
import ConfirmDialog from '../ui/ConfirmDialog';

// ─────────────────────────────────────────────────────────────────────────────
// ClinicCommunications — Mejora #19 (completada)
//
// Comunicados a clínicas por correo, in-app y Slack, con plantillas
// reutilizables y seguimiento de entrega por clínica y canal.
// Consume /api/v1/communications/* (ver backend/app/routers/clinic_communications.py).
// ─────────────────────────────────────────────────────────────────────────────

const BASE = '/api/v1/communications';
const CHANNELS = ['email', 'in_app', 'slack'];
const TIERS = ['trial', 'smb', 'enterprise'];
const STATUSES = ['active', 'warning', 'critical'];

const STATUS_CHIP = {
  sent: 'bg-wellq-green/10 text-wellq-green',
  partial: 'bg-amber-500/10 text-amber-600 dark:text-amber-400',
  failed: 'bg-red-500/10 text-red-600 dark:text-red-400',
  skipped: 'bg-wellq-gray/10 text-wellq-gray',
  sending: 'bg-wellq-cyan/10 text-wellq-cyan',
};

const inputCls = 'w-full bg-wellq-gray/5 dark:bg-white/5 border border-wellq-gray/20 rounded-lg px-3 py-2 text-sm text-wellq-dark dark:text-white focus:outline-none focus:ring-2 focus:ring-wellq-cyan/40';
const labelCls = 'block text-[11px] font-bold uppercase tracking-wider text-wellq-gray mb-1';

const fmtDateTime = (value, locale) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString(locale === 'es' ? 'es-CL' : 'en-US', {
    day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit',
  });
};

const ChannelPicker = ({ value, onChange, disabled }) => {
  const { t } = useLanguage();
  const toggle = (ch) => onChange(value.includes(ch) ? value.filter((c) => c !== ch) : [...value, ch]);
  return (
    <div className="flex flex-wrap gap-2">
      {CHANNELS.map((ch) => (
        <label key={ch} className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border text-xs font-semibold cursor-pointer ${
          value.includes(ch) ? 'border-wellq-cyan bg-wellq-cyan/10 text-wellq-dark dark:text-white' : 'border-wellq-gray/20 text-wellq-gray'
        }`}>
          <input type="checkbox" className="accent-wellq-cyan" checked={value.includes(ch)} disabled={disabled} onChange={() => toggle(ch)} />
          {t(`platform.comms.channel_${ch}`)}
        </label>
      ))}
    </div>
  );
};

// ── Formulario de comunicado ────────────────────────────────────────────────
const Composer = ({ templates, clinics, canEdit, onSent }) => {
  const { t } = useLanguage();
  const [templateId, setTemplateId] = useState('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [channels, setChannels] = useState(['email', 'in_app']);
  const [audType, setAudType] = useState('all');
  const [audValues, setAudValues] = useState([]);
  const [clinicFilter, setClinicFilter] = useState('');
  const [audience, setAudience] = useState(null);
  const [preview, setPreview] = useState(null);
  const [confirm, setConfirm] = useState(false);
  const [sending, setSending] = useState(false);

  const audiencePayload = useMemo(() => ({ type: audType, values: audType === 'all' ? [] : audValues }), [audType, audValues]);

  useEffect(() => { setAudience(null); }, [audiencePayload]);

  const applyTemplate = (id) => {
    setTemplateId(id);
    const tpl = templates.find((x) => x.id === id);
    if (tpl) {
      setSubject(tpl.subject);
      setBody(tpl.body);
      setChannels(tpl.channels?.length ? tpl.channels : ['email', 'in_app']);
    }
  };

  const toggleValue = (v) => setAudValues((vals) => (vals.includes(v) ? vals.filter((x) => x !== v) : [...vals, v]));

  const loadAudience = async () => {
    try {
      const res = await apiFetch(`${BASE}/audience`, { method: 'POST', body: JSON.stringify(audiencePayload) });
      setAudience(res?.data ?? null);
      return res?.data ?? null;
    } catch (err) {
      toast.error(err.message);
      return null;
    }
  };

  const loadPreview = async () => {
    try {
      const res = await apiFetch(`${BASE}/preview`, { method: 'POST', body: JSON.stringify({ subject, body }) });
      setPreview(res?.data ?? null);
    } catch (err) {
      toast.error(err.message);
    }
  };

  const askSend = async () => {
    const aud = audience ?? await loadAudience();
    if (!aud) return;
    if (aud.total === 0) { toast.error(t('platform.comms.audienceEmpty')); return; }
    if (aud.too_many) { toast.error(t('platform.comms.audienceTooMany', { n: aud.max_recipients })); return; }
    setConfirm(true);
  };

  const send = async () => {
    setConfirm(false);
    setSending(true);
    try {
      const res = await apiFetch(`${BASE}/campaigns`, {
        method: 'POST',
        body: JSON.stringify({ subject, body, channels, audience: audiencePayload, template_id: templateId || null }),
      });
      const c = res?.data;
      toast.success(t('platform.comms.sentToast', { n: c?.total_clinics ?? 0, email: c?.email?.sent ?? 0, inapp: c?.in_app_delivered ?? 0 }));
      setPreview(null);
      onSent?.();
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSending(false);
    }
  };

  const visibleClinics = clinics.filter((c) => !clinicFilter || (c.name ?? '').toLowerCase().includes(clinicFilter.toLowerCase()));
  const canSend = canEdit && subject.trim() && body.trim() && channels.length > 0 && (audType === 'all' || audValues.length > 0);

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <label>
          <span className={labelCls}>{t('platform.comms.template')}</span>
          <select className={inputCls} value={templateId} onChange={(e) => applyTemplate(e.target.value)}>
            <option value="">{t('platform.comms.noTemplate')}</option>
            {templates.map((tpl) => <option key={tpl.id} value={tpl.id}>{tpl.name}</option>)}
          </select>
        </label>
        <div>
          <span className={labelCls}>{t('platform.comms.channels')}</span>
          <ChannelPicker value={channels} onChange={setChannels} disabled={!canEdit} />
        </div>
      </div>

      <label className="block">
        <span className={labelCls}>{t('platform.comms.subject')}</span>
        <input className={inputCls} value={subject} maxLength={200} onChange={(e) => setSubject(e.target.value)} />
      </label>
      <label className="block">
        <span className={labelCls}>{t('platform.comms.body')}</span>
        <textarea className={`${inputCls} min-h-[120px]`} value={body} maxLength={10000} onChange={(e) => setBody(e.target.value)} />
        <span className="text-[11px] text-wellq-gray">{t('platform.comms.variablesHint')}</span>
      </label>

      <div>
        <span className={labelCls}>{t('platform.comms.audience')}</span>
        <div className="flex flex-wrap gap-2 mb-2">
          {['all', 'tier', 'status', 'clinics'].map((type) => (
            <button key={type} type="button" onClick={() => { setAudType(type); setAudValues([]); }}
              className={`px-3 py-1.5 rounded-lg text-xs font-bold ${audType === type ? 'bg-wellq-cyan text-wellq-black' : 'bg-wellq-gray/10 text-wellq-gray hover:bg-wellq-gray/20'}`}>
              {t(`platform.comms.aud_${type}`)}
            </button>
          ))}
        </div>
        {audType === 'tier' && (
          <div className="flex flex-wrap gap-3">
            {TIERS.map((v) => (
              <label key={v} className="inline-flex items-center gap-1.5 text-xs text-wellq-dark dark:text-white">
                <input type="checkbox" className="accent-wellq-cyan" checked={audValues.includes(v)} onChange={() => toggleValue(v)} /> {v}
              </label>
            ))}
          </div>
        )}
        {audType === 'status' && (
          <div className="flex flex-wrap gap-3">
            {STATUSES.map((v) => (
              <label key={v} className="inline-flex items-center gap-1.5 text-xs text-wellq-dark dark:text-white">
                <input type="checkbox" className="accent-wellq-cyan" checked={audValues.includes(v)} onChange={() => toggleValue(v)} /> {t(`platform.comms.status_${v}`)}
              </label>
            ))}
          </div>
        )}
        {audType === 'clinics' && (
          <div className="border border-wellq-gray/20 rounded-lg p-2">
            <input className={`${inputCls} mb-2`} placeholder={t('platform.comms.searchClinic')} value={clinicFilter} onChange={(e) => setClinicFilter(e.target.value)} />
            <div className="max-h-40 overflow-y-auto space-y-1">
              {visibleClinics.map((c) => (
                <label key={c.clinic_id} className="flex items-center gap-2 text-xs text-wellq-dark dark:text-white">
                  <input type="checkbox" className="accent-wellq-cyan" checked={audValues.includes(c.clinic_id)} onChange={() => toggleValue(c.clinic_id)} />
                  {c.name}
                </label>
              ))}
            </div>
            <p className="text-[11px] text-wellq-gray mt-1">{t('platform.comms.selectedN', { n: audValues.length })}</p>
          </div>
        )}
        {audience && (
          <p className="mt-2 text-xs text-wellq-dark dark:text-white flex items-center gap-1.5">
            <Users size={13} className="text-wellq-gray" />
            {t('platform.comms.audienceSummary', { n: audience.total, email: audience.with_email, noemail: audience.without_email })}
          </p>
        )}
      </div>

      {preview && (
        <div className="rounded-xl border border-wellq-gray/20 p-4 bg-wellq-gray/3 dark:bg-white/[0.02]">
          <div className="flex items-start justify-between gap-2">
            <p className="text-[11px] text-wellq-gray">{t('platform.comms.previewFor', { clinic: preview.clinic_name ?? '—' })}</p>
            <button type="button" onClick={() => setPreview(null)} aria-label={t('platform.comms.closePreview')}><X size={14} className="text-wellq-gray" /></button>
          </div>
          <p className="text-sm font-bold text-wellq-dark dark:text-white mt-1">{preview.subject}</p>
          <p className="text-sm text-wellq-dark dark:text-white/90 whitespace-pre-wrap mt-2">{preview.body}</p>
        </div>
      )}

      <div className="flex flex-wrap justify-end gap-2">
        <button type="button" onClick={loadAudience} className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-bold bg-wellq-gray/10 text-wellq-dark dark:text-white hover:bg-wellq-gray/20">
          <Users size={14} /> {t('platform.comms.checkAudience')}
        </button>
        <button type="button" onClick={loadPreview} disabled={!subject.trim() && !body.trim()} className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-bold bg-wellq-gray/10 text-wellq-dark dark:text-white hover:bg-wellq-gray/20 disabled:opacity-40">
          <Eye size={14} /> {t('platform.comms.preview')}
        </button>
        {canEdit && (
          <button type="button" onClick={askSend} disabled={!canSend || sending} className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-bold bg-wellq-cyan text-wellq-black hover:opacity-90 disabled:opacity-40">
            {sending ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
            {sending ? t('platform.comms.sending') : t('platform.comms.send')}
          </button>
        )}
      </div>

      <ConfirmDialog
        open={confirm}
        title={t('platform.comms.confirmTitle')}
        message={t('platform.comms.confirmMsg', { n: audience?.total ?? 0, channels: channels.map((c) => t(`platform.comms.channel_${c}`)).join(', ') })}
        onConfirm={send}
        onCancel={() => setConfirm(false)}
      />
    </div>
  );
};

// ── Plantillas ──────────────────────────────────────────────────────────────
const EMPTY_TPL = { name: '', subject: '', body: '', channels: ['email', 'in_app'] };

const Templates = ({ templates, canEdit, onChanged }) => {
  const { t } = useLanguage();
  const [editing, setEditing] = useState(null);   // null | 'new' | template
  const [form, setForm] = useState(EMPTY_TPL);
  const [saving, setSaving] = useState(false);
  const [toDelete, setToDelete] = useState(null);

  const open = (tpl) => {
    setEditing(tpl ?? 'new');
    setForm(tpl ? { name: tpl.name, subject: tpl.subject, body: tpl.body, channels: tpl.channels } : EMPTY_TPL);
  };

  const save = async () => {
    setSaving(true);
    try {
      const isNew = editing === 'new';
      await apiFetch(isNew ? `${BASE}/templates` : `${BASE}/templates/${editing.id}`, {
        method: isNew ? 'POST' : 'PUT', body: JSON.stringify(form),
      });
      toast.success(t('platform.comms.templateSaved', { name: form.name }));
      setEditing(null);
      onChanged();
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    const tpl = toDelete;
    setToDelete(null);
    try {
      await apiFetch(`${BASE}/templates/${tpl.id}`, { method: 'DELETE' });
      toast.success(t('platform.comms.templateDeleted', { name: tpl.name }));
      onChanged();
    } catch (err) {
      toast.error(err.message);
    }
  };

  if (editing) {
    return (
      <div className="space-y-3">
        <label className="block"><span className={labelCls}>{t('platform.comms.templateName')}</span>
          <input className={inputCls} value={form.name} maxLength={120} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} /></label>
        <label className="block"><span className={labelCls}>{t('platform.comms.subject')}</span>
          <input className={inputCls} value={form.subject} maxLength={200} onChange={(e) => setForm((f) => ({ ...f, subject: e.target.value }))} /></label>
        <label className="block"><span className={labelCls}>{t('platform.comms.body')}</span>
          <textarea className={`${inputCls} min-h-[120px]`} value={form.body} onChange={(e) => setForm((f) => ({ ...f, body: e.target.value }))} />
          <span className="text-[11px] text-wellq-gray">{t('platform.comms.variablesHint')}</span></label>
        <div><span className={labelCls}>{t('platform.comms.channels')}</span>
          <ChannelPicker value={form.channels} onChange={(channels) => setForm((f) => ({ ...f, channels }))} /></div>
        <div className="flex justify-end gap-2">
          <button type="button" onClick={() => setEditing(null)} className="px-3 py-2 rounded-lg text-xs font-bold text-wellq-gray hover:bg-wellq-gray/10">{t('platform.comms.cancel')}</button>
          <button type="button" onClick={save} disabled={saving || !form.name.trim() || !form.subject.trim() || !form.body.trim() || !form.channels.length}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-bold bg-wellq-cyan text-wellq-black disabled:opacity-40">
            {saving && <Loader2 size={14} className="animate-spin" />} {t('platform.comms.save')}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div>
      {canEdit && (
        <div className="flex justify-end mb-3">
          <button type="button" onClick={() => open(null)} className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-bold bg-wellq-cyan text-wellq-black">
            <Plus size={14} /> {t('platform.comms.newTemplate')}
          </button>
        </div>
      )}
      {templates.length === 0 ? (
        <p className="text-xs text-wellq-gray py-4 text-center">{t('platform.comms.noTemplates')}</p>
      ) : (
        <div className="space-y-2">
          {templates.map((tpl) => (
            <div key={tpl.id} className="flex items-start justify-between gap-3 p-3 rounded-xl border border-wellq-gray/10 dark:border-white/5">
              <div className="min-w-0">
                <p className="text-sm font-semibold text-wellq-dark dark:text-white">{tpl.name}</p>
                <p className="text-xs text-wellq-gray truncate">{tpl.subject}</p>
                <p className="text-[11px] text-wellq-gray mt-0.5">{tpl.channels.map((c) => t(`platform.comms.channel_${c}`)).join(' · ')}</p>
              </div>
              {canEdit && (
                <div className="flex gap-1 shrink-0">
                  <button type="button" onClick={() => open(tpl)} aria-label={t('platform.comms.edit')} className="p-1.5 rounded hover:bg-wellq-gray/10"><Pencil size={14} className="text-wellq-gray" /></button>
                  <button type="button" onClick={() => setToDelete(tpl)} aria-label={t('platform.comms.delete')} className="p-1.5 rounded hover:bg-red-500/10"><Trash2 size={14} className="text-red-500" /></button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      <ConfirmDialog
        open={!!toDelete}
        title={t('platform.comms.deleteTitle')}
        message={t('platform.comms.deleteMsg', { name: toDelete?.name ?? '' })}
        onConfirm={remove}
        onCancel={() => setToDelete(null)}
      />
    </div>
  );
};

// ── Enviados ────────────────────────────────────────────────────────────────
const SentList = ({ campaigns }) => {
  const { t, locale } = useLanguage();
  const [openId, setOpenId] = useState(null);
  const [detail, setDetail] = useState(null);

  const toggle = async (id) => {
    if (openId === id) { setOpenId(null); return; }
    setOpenId(id);
    setDetail(null);
    try {
      const res = await apiFetch(`${BASE}/campaigns/${id}`);
      setDetail(res?.data ?? null);
    } catch (err) {
      toast.error(err.message);
    }
  };

  if (campaigns.length === 0) {
    return <p className="text-xs text-wellq-gray py-4 text-center">{t('platform.comms.noCampaigns')}</p>;
  }

  return (
    <div className="space-y-2">
      {campaigns.map((c) => (
        <div key={c.id} className="rounded-xl border border-wellq-gray/10 dark:border-white/5">
          <button type="button" onClick={() => toggle(c.id)} className="w-full flex items-center justify-between gap-3 p-3 text-left">
            <div className="min-w-0">
              <p className="text-sm font-semibold text-wellq-dark dark:text-white truncate">{c.subject}</p>
              <p className="text-[11px] text-wellq-gray">
                {fmtDateTime(c.created_at, locale)} · {c.created_by ?? '—'} · {t('platform.comms.clinicsN', { n: c.total_clinics })}
              </p>
              <p className="text-[11px] text-wellq-gray mt-0.5">
                {c.channels.includes('email') && `${t('platform.comms.channel_email')}: ${t('platform.comms.emailCounts', { sent: c.email.sent, failed: c.email.failed, skipped: c.email.skipped })}`}
                {c.channels.includes('in_app') && ` · ${t('platform.comms.channel_in_app')}: ${c.in_app_delivered}`}
                {c.channels.includes('slack') && ` · Slack: ${t(`platform.comms.st_${c.slack_status ?? 'skipped'}`)}`}
              </p>
            </div>
            <span className="flex items-center gap-2 shrink-0">
              <span className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${STATUS_CHIP[c.status] ?? STATUS_CHIP.skipped}`}>{t(`platform.comms.st_${c.status}`)}</span>
              {openId === c.id ? <ChevronUp size={14} className="text-wellq-gray" /> : <ChevronDown size={14} className="text-wellq-gray" />}
            </span>
          </button>
          {openId === c.id && (
            <div className="px-3 pb-3 overflow-x-auto">
              {!detail ? <Loader2 size={16} className="animate-spin text-wellq-gray" /> : (
                <table className="w-full text-xs">
                  <thead>
                    <tr className="text-left text-[10px] uppercase tracking-wider text-wellq-gray">
                      <th className="py-1.5 pr-3">{t('platform.comms.colClinic')}</th>
                      <th className="py-1.5 pr-3">{t('platform.comms.colChannel')}</th>
                      <th className="py-1.5 pr-3">{t('platform.comms.colStatus')}</th>
                      <th className="py-1.5">{t('platform.comms.colDetail')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.deliveries.map((d) => (
                      <tr key={d.id} className="border-t border-wellq-gray/5 dark:border-white/5">
                        <td className="py-1.5 pr-3 text-wellq-dark dark:text-white/90">{d.clinic_name ?? d.clinic_id}</td>
                        <td className="py-1.5 pr-3 text-wellq-gray">{t(`platform.comms.channel_${d.channel}`)}</td>
                        <td className="py-1.5 pr-3"><span className={`px-1.5 py-0.5 rounded text-[10px] font-bold uppercase ${STATUS_CHIP[d.status] ?? STATUS_CHIP.skipped}`}>{t(`platform.comms.st_${d.status}`)}</span></td>
                        <td className="py-1.5 text-wellq-gray">{d.recipient_email ?? ''}{d.detail ? ` ${d.detail}` : ''}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
};

// ── Tarjeta principal ───────────────────────────────────────────────────────
export const ClinicCommunications = () => {
  const { t } = useLanguage();
  const canEdit = useHasPermission('platform.manage');
  const [tab, setTab] = useState('compose');
  const [templates, setTemplates] = useState([]);
  const [campaigns, setCampaigns] = useState([]);
  const [clinics, setClinics] = useState([]);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      const [tplRes, cmpRes, clinicsRes] = await Promise.all([
        apiFetch(`${BASE}/templates`),
        apiFetch(`${BASE}/campaigns?limit=20`),
        apiFetch('/api/clinics?page_size=500&sort_by=name').catch(() => null),
      ]);
      setTemplates(tplRes?.data ?? []);
      setCampaigns(cmpRes?.data ?? []);
      setClinics(clinicsRes?.data ?? []);
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const TABS = [
    { id: 'compose', icon: Send, label: t('platform.comms.tabCompose') },
    { id: 'templates', icon: FileText, label: t('platform.comms.tabTemplates') },
    { id: 'sent', icon: History, label: t('platform.comms.tabSent') },
  ];

  return (
    <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }}
      className="bg-white dark:bg-wellq-dark rounded-2xl p-6 shadow-sm border border-wellq-gray/20 dark:border-wellq-gray/30">
      <div className="flex items-start gap-3 mb-5">
        <div className="w-10 h-10 rounded-xl flex items-center justify-center bg-wellq-cyan/10 ring-1 ring-wellq-cyan/20">
          <Megaphone size={18} className="text-wellq-cyan" />
        </div>
        <div>
          <h3 className="font-bold text-wellq-dark dark:text-white text-base tracking-tight">{t('platform.comms.title')}</h3>
          <p className="text-xs text-wellq-gray mt-0.5">{t('platform.comms.subtitle')}</p>
        </div>
      </div>

      {error ? (
        <p className="text-sm text-red-500">{t('platform.comms.errorLoad')}</p>
      ) : (
        <>
          <div className="flex gap-1.5 bg-wellq-gray/5 dark:bg-white/[0.03] p-1.5 rounded-xl mb-5 w-fit">
            {TABS.map(({ id, icon: Icon, label }) => (
              <button key={id} type="button" onClick={() => setTab(id)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold ${tab === id ? 'bg-white dark:bg-wellq-dark text-wellq-dark dark:text-white shadow-sm' : 'text-wellq-gray'}`}>
                <Icon size={13} /> {label}
              </button>
            ))}
          </div>
          {tab === 'compose' && <Composer templates={templates} clinics={clinics} canEdit={canEdit} onSent={() => { load(); setTab('sent'); }} />}
          {tab === 'templates' && <Templates templates={templates} canEdit={canEdit} onChanged={load} />}
          {tab === 'sent' && <SentList campaigns={campaigns} />}
        </>
      )}
    </motion.div>
  );
};

export default ClinicCommunications;
