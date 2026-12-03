import React, { useEffect, useMemo, useState } from 'react';
import { Building2, ChevronDown, ChevronUp, Loader2, Play, Save } from 'lucide-react';
import { toast } from 'sonner';
import { saveClinicSyncSchedule, runClinicSync } from '../../api/client';
import { useLanguage } from '../../contexts/LanguageContext';

// ─────────────────────────────────────────────────────────────────────────────
// ClinicSyncSchedules — Recomendación #7 (programación por clínica)
//
// Cada clínica puede tener su propia frecuencia (6, 12 o 24 h) y, si es
// diaria, una hora fija para sincronizarla de noche. El backend guarda la hora
// en UTC; aquí se muestra y se elige en la hora local del navegador.
// ─────────────────────────────────────────────────────────────────────────────

const FREQUENCIES = [6, 12, 24];
const HOURS = Array.from({ length: 24 }, (_, h) => h);

// Diferencia horaria del navegador respecto de UTC, en horas enteras.
const offsetHours = () => Math.round(new Date().getTimezoneOffset() / 60);
export const localToUtcHour = (hour) => ((hour + offsetHours()) % 24 + 24) % 24;
export const utcToLocalHour = (hour) => ((hour - offsetHours()) % 24 + 24) % 24;

const fmtDateTime = (value, locale) => {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleString(locale === 'es' ? 'es-CL' : 'en-US', {
    day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit',
  });
};

const RUN_CHIP = {
  completed: 'bg-wellq-green/10 text-wellq-green',
  partial: 'bg-amber-500/10 text-amber-600 dark:text-amber-400',
  failed: 'bg-red-500/10 text-red-600 dark:text-red-400',
};

const toDraft = (row) => ({
  enabled: !!row.enabled,
  frequency_hours: row.frequency_hours ?? 24,
  local_hour: row.run_hour_utc == null ? '' : String(utcToLocalHour(row.run_hour_utc)),
});

const ScheduleRow = ({ row, canEdit, busy, onSaved, onRun }) => {
  const { t, locale } = useLanguage();
  const [draft, setDraft] = useState(() => toDraft(row));
  const [saving, setSaving] = useState(false);

  useEffect(() => { setDraft(toDraft(row)); }, [row]);

  const dirty = useMemo(() => {
    const base = toDraft(row);
    return base.enabled !== draft.enabled
      || base.frequency_hours !== draft.frequency_hours
      || base.local_hour !== draft.local_hour;
  }, [row, draft]);

  const save = async () => {
    setSaving(true);
    try {
      const isDaily = draft.frequency_hours === 24;
      await saveClinicSyncSchedule(row.clinic_id, {
        enabled: draft.enabled,
        frequency_hours: draft.frequency_hours,
        run_hour_utc: isDaily && draft.local_hour !== '' ? localToUtcHour(Number(draft.local_hour)) : null,
      });
      toast.success(t('platform.sync.clinicScheduleSaved', { clinic: row.clinic_name }));
      onSaved();
    } catch (err) {
      toast.error(err.message || t('platform.sync.runFailed'));
    } finally {
      setSaving(false);
    }
  };

  const statusChip = RUN_CHIP[row.last_status];

  return (
    <tr className="border-t border-wellq-gray/5 dark:border-white/5 align-middle">
      <td className="py-2 pr-3">
        <p className="font-semibold text-wellq-dark dark:text-white/90 truncate max-w-[200px]">{row.clinic_name}</p>
        <p className="text-[10px] text-wellq-gray">{row.clinic_id}</p>
      </td>
      <td className="py-2 pr-3">
        <label className="inline-flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={draft.enabled}
            disabled={!canEdit}
            onChange={(e) => setDraft((d) => ({ ...d, enabled: e.target.checked }))}
            className="accent-wellq-cyan w-4 h-4"
            aria-label={t('platform.sync.clinicEnabled')}
          />
          <span className="text-wellq-gray">{draft.enabled ? t('platform.sync.clinicOn') : t('platform.sync.clinicOff')}</span>
        </label>
      </td>
      <td className="py-2 pr-3">
        <select
          value={draft.frequency_hours}
          disabled={!canEdit}
          onChange={(e) => {
            const value = Number(e.target.value);
            setDraft((d) => ({ ...d, frequency_hours: value, local_hour: value === 24 ? d.local_hour : '' }));
          }}
          className="bg-wellq-gray/5 dark:bg-white/5 border border-wellq-gray/20 rounded-lg px-2 py-1 text-xs"
          aria-label={t('platform.sync.frequency')}
        >
          {FREQUENCIES.map((h) => <option key={h} value={h}>{h} h</option>)}
        </select>
      </td>
      <td className="py-2 pr-3">
        <select
          value={draft.local_hour}
          disabled={!canEdit || draft.frequency_hours !== 24}
          onChange={(e) => setDraft((d) => ({ ...d, local_hour: e.target.value }))}
          className="bg-wellq-gray/5 dark:bg-white/5 border border-wellq-gray/20 rounded-lg px-2 py-1 text-xs disabled:opacity-40"
          aria-label={t('platform.sync.clinicHour')}
        >
          <option value="">{t('platform.sync.clinicAnyHour')}</option>
          {HOURS.map((h) => <option key={h} value={String(h)}>{String(h).padStart(2, '0')}:00</option>)}
        </select>
      </td>
      <td className="py-2 pr-3 whitespace-nowrap">
        {row.last_run_at ? (
          <span className="flex items-center gap-1.5">
            <span className="text-wellq-dark dark:text-white/80">{fmtDateTime(row.last_run_at, locale)}</span>
            {statusChip && (
              <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold uppercase ${statusChip}`}>
                {t(`platform.sync.runStatus${row.last_status.charAt(0).toUpperCase()}${row.last_status.slice(1)}`)}
              </span>
            )}
          </span>
        ) : <span className="text-wellq-gray">{t('platform.sync.neverRun')}</span>}
      </td>
      <td className="py-2 pr-3 whitespace-nowrap text-wellq-gray">
        {row.enabled && row.next_run_at ? fmtDateTime(row.next_run_at, locale) : '—'}
      </td>
      {canEdit && (
        <td className="py-2 text-right whitespace-nowrap">
          <button
            type="button"
            onClick={save}
            disabled={!dirty || saving}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-bold bg-wellq-gray/10 text-wellq-dark dark:text-white hover:bg-wellq-gray/20 disabled:opacity-40 mr-1"
          >
            {saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
            {t('platform.sync.clinicSave')}
          </button>
          <button
            type="button"
            onClick={() => onRun(row)}
            disabled={busy}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-bold bg-wellq-cyan text-wellq-black hover:opacity-90 disabled:opacity-40"
          >
            <Play size={12} />
            {t('platform.sync.clinicRun')}
          </button>
        </td>
      )}
    </tr>
  );
};

export const ClinicSyncSchedules = ({ schedules = [], canEdit, busy, onChanged, onRunStart, onRunEnd }) => {
  const { t } = useLanguage();
  const [open, setOpen] = useState(false);
  const enabledCount = schedules.filter((s) => s.enabled).length;

  const runClinic = async (row) => {
    onRunStart?.();
    try {
      const res = await runClinicSync(row.clinic_id);
      const status = res?.data?.status;
      if (status === 'failed') toast.error(t('platform.sync.clinicRunFailed', { clinic: row.clinic_name }));
      else toast.success(t('platform.sync.clinicRunDone', { clinic: row.clinic_name }));
    } catch (err) {
      toast.error(err.message || t('platform.sync.runFailed'));
    } finally {
      onRunEnd?.();
      onChanged?.();
    }
  };

  return (
    <div className="mt-5 pt-4 border-t border-wellq-gray/10 dark:border-white/5">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between text-xs font-bold text-wellq-gray uppercase tracking-wider hover:text-wellq-dark dark:hover:text-white transition-colors"
      >
        <span className="flex items-center gap-2">
          <Building2 size={14} />
          {t('platform.sync.clinicSchedulesTitle')}
          <span className="normal-case font-semibold tracking-normal">
            ({t('platform.sync.clinicSchedulesCount', { n: enabledCount })})
          </span>
        </span>
        {open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
      </button>

      {open && (
        <div className="mt-3">
          <p className="text-[11px] text-wellq-gray mb-3">{t('platform.sync.clinicSchedulesHint')}</p>
          {schedules.length === 0 ? (
            <p className="text-xs text-wellq-gray py-3 text-center">{t('platform.sync.clinicSchedulesEmpty')}</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-[10px] uppercase tracking-wider text-wellq-gray">
                    <th className="py-2 pr-3 font-bold">{t('platform.sync.clinicCol')}</th>
                    <th className="py-2 pr-3 font-bold">{t('platform.sync.clinicEnabled')}</th>
                    <th className="py-2 pr-3 font-bold">{t('platform.sync.frequency')}</th>
                    <th className="py-2 pr-3 font-bold">{t('platform.sync.clinicHour')}</th>
                    <th className="py-2 pr-3 font-bold">{t('platform.sync.clinicLastRun')}</th>
                    <th className="py-2 pr-3 font-bold">{t('platform.sync.nextRun')}</th>
                    {canEdit && <th className="py-2" />}
                  </tr>
                </thead>
                <tbody>
                  {schedules.map((row) => (
                    <ScheduleRow
                      key={row.clinic_id}
                      row={row}
                      canEdit={canEdit}
                      busy={busy}
                      onSaved={onChanged}
                      onRun={runClinic}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default ClinicSyncSchedules;
