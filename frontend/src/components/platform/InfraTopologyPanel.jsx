import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { Network, RefreshCw, AlertTriangle } from 'lucide-react';
import { apiFetch } from '../../api/client';
import { useLanguage } from '../../contexts/LanguageContext';
import { Skeleton } from '../ui';

// ─────────────────────────────────────────────────────────────────────────────
// InfraTopologyPanel — Recomendación #5 (completada)
//
// Diagrama interactivo de la infraestructura con el estado de cada nodo:
// contenedor de la API (CPU, memoria, pool de conexiones), Neon (conexiones,
// consultas en curso), Cloud Run (Cloud Monitoring, opcional) y servicios
// externos. Al hacer clic en un nodo se ve su detalle.
// Consume GET /api/platform/telemetry/infrastructure (cada 15 s con la pestaña visible).
// ─────────────────────────────────────────────────────────────────────────────

const REFRESH_MS = 15000;

const NODES = {
  frontend: { x: 80, y: 150, w: 120 },
  cloud_run: { x: 310, y: 45, w: 130 },
  api: { x: 310, y: 150, w: 130 },
  neon: { x: 590, y: 35, w: 130 },
  mongodb: { x: 590, y: 92, w: 130 },
  gemini: { x: 590, y: 150, w: 130 },
  email: { x: 590, y: 208, w: 130 },
  slack: { x: 590, y: 265, w: 130 },
};

const COLORS = {
  ok: '#10b981',
  warning: '#f59e0b',
  critical: '#ef4444',
  unknown: '#94a3b8',
  off: '#94a3b8',
  idle: '#38bdf8',
};

const fmtNum = (v, digits = 1) => (v == null ? '—' : Number(v).toFixed(digits));

const Bar = ({ pct }) => (
  <div className="h-1.5 rounded-full bg-wellq-gray/10 overflow-hidden mt-1">
    <div className="h-full transition-all" style={{
      width: `${Math.min(100, pct ?? 0)}%`,
      background: pct == null ? COLORS.unknown : pct >= 90 ? COLORS.critical : pct >= 70 ? COLORS.warning : COLORS.ok,
    }} />
  </div>
);

const Stat = ({ label, value, pct }) => (
  <div className="p-3 rounded-xl bg-wellq-gray/3 dark:bg-white/[0.02] border border-wellq-gray/5 dark:border-white/5">
    <p className="text-[10px] font-bold uppercase tracking-wider text-wellq-gray">{label}</p>
    <p className="text-sm font-bold text-wellq-dark dark:text-white tabular-nums">{value}</p>
    {pct !== undefined && <Bar pct={pct} />}
  </div>
);

const Sparkline = ({ points }) => {
  if (!points?.length) return null;
  const values = points.map((p) => p.v);
  const max = Math.max(...values, 1);
  const d = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${(i / Math.max(points.length - 1, 1)) * 100},${30 - (p.v / max) * 28}`).join(' ');
  return (
    <svg viewBox="0 0 100 30" className="w-full h-8 mt-1" preserveAspectRatio="none" aria-hidden="true">
      <path d={d} fill="none" stroke="#06b6d4" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg>
  );
};

const NotConfigured = ({ reason, hint }) => {
  const { t } = useLanguage();
  return (
    <div className="p-3 rounded-xl border border-dashed border-wellq-gray/30 text-xs text-wellq-gray">
      <p className="font-semibold">{t('platform.infra.notConfigured')}</p>
      {reason && <p className="mt-1">{reason}</p>}
      {hint && <p className="mt-1">{hint}</p>}
    </div>
  );
};

const Detail = ({ node, data }) => {
  const { t } = useLanguage();
  const { api, pool, database, cloud_run: cloud, neon_api: neon, services } = data;

  if (node === 'api') {
    return (
      <div className="grid grid-cols-2 gap-2">
        <Stat label={t('platform.infra.cpu')} value={`${fmtNum(api.cpu_percent)} %`} pct={api.cpu_percent} />
        <Stat label={t('platform.infra.memory')} value={api.memory_limit_mb ? `${fmtNum(api.memory_mb, 0)} / ${fmtNum(api.memory_limit_mb, 0)} MB` : `${fmtNum(api.memory_mb, 0)} MB`} pct={api.memory_percent ?? undefined} />
        <Stat label={t('platform.infra.pool')} value={pool.available ? `${pool.in_use} / ${pool.capacity}` : '—'} pct={pool.available ? pool.usage_percent : undefined} />
        <Stat label={t('platform.infra.uptime')} value={`${Math.floor(api.uptime_seconds / 3600)} h ${Math.floor((api.uptime_seconds % 3600) / 60)} min`} />
        <p className="col-span-2 text-[11px] text-wellq-gray">{t('platform.infra.apiHint')}</p>
      </div>
    );
  }

  if (node === 'cloud_run') {
    if (!cloud.configured) return <NotConfigured reason={cloud.reason} hint={t('platform.infra.cloudRunHint')} />;
    return (
      <div className="grid grid-cols-2 gap-2">
        {[
          ['cpu_percent', t('platform.infra.cpuP95'), '%'],
          ['memory_percent', t('platform.infra.memoryP95'), '%'],
          ['instances', t('platform.infra.instances'), ''],
          ['requests_per_second', t('platform.infra.rps'), '/s'],
          ['latency_p95_ms', t('platform.infra.latencyP95'), 'ms'],
        ].map(([key, label, unit]) => (
          <div key={key} className="p-3 rounded-xl bg-wellq-gray/3 dark:bg-white/[0.02] border border-wellq-gray/5 dark:border-white/5">
            <p className="text-[10px] font-bold uppercase tracking-wider text-wellq-gray">{label}</p>
            <p className="text-sm font-bold text-wellq-dark dark:text-white tabular-nums">{fmtNum(cloud[key])} {unit}</p>
            <Sparkline points={cloud.series?.[key]} />
          </div>
        ))}
        <p className="col-span-2 text-[11px] text-wellq-gray">{t('platform.infra.cloudRunWindow', { service: cloud.service })}</p>
      </div>
    );
  }

  if (node === 'neon') {
    return (
      <div className="space-y-3">
        {database.available ? (
          <div className="grid grid-cols-3 gap-2">
            <Stat label={t('platform.infra.connections')} value={`${database.connections} / ${database.max_connections}`} pct={database.connections_percent} />
            <Stat label={t('platform.infra.activeConnections')} value={database.active_connections} />
            <Stat label={t('platform.infra.dbSize')} value={`${fmtNum(database.size_mb)} MB`} />
          </div>
        ) : <NotConfigured reason={database.reason} />}

        {neon.configured ? (
          <div className="text-xs text-wellq-dark dark:text-white/90 space-y-1">
            {neon.compute.map((c) => (
              <p key={c.id}>
                <span className="font-semibold">{t('platform.infra.compute')}</span> {c.type}: {c.state} · {c.min_cu}–{c.max_cu} CU
              </p>
            ))}
            {neon.storage_mb != null && <p>{t('platform.infra.storage')}: {fmtNum(neon.storage_mb)} MB</p>}
          </div>
        ) : <p className="text-[11px] text-wellq-gray">{t('platform.infra.neonApiOff')}</p>}

        {database.available && (
          <div>
            <p className="text-[10px] font-bold uppercase tracking-wider text-wellq-gray mb-1">{t('platform.infra.runningQueries')}</p>
            {database.running_queries.length === 0 ? (
              <p className="text-xs text-wellq-gray">{t('platform.infra.noRunningQueries')}</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead><tr className="text-left text-[10px] uppercase text-wellq-gray">
                    <th className="py-1 pr-2">PID</th><th className="py-1 pr-2">{t('platform.infra.seconds')}</th>
                    <th className="py-1 pr-2">{t('platform.infra.state')}</th><th className="py-1">SQL</th>
                  </tr></thead>
                  <tbody>
                    {database.running_queries.map((q) => (
                      <tr key={q.pid} className="border-t border-wellq-gray/5 dark:border-white/5 align-top">
                        <td className="py-1 pr-2 tabular-nums">{q.pid}</td>
                        <td className={`py-1 pr-2 tabular-nums ${q.seconds > 30 ? 'text-red-500 font-bold' : ''}`}>{fmtNum(q.seconds, 2)}</td>
                        <td className="py-1 pr-2">{q.state}</td>
                        <td className="py-1 font-mono text-[10px] break-all text-wellq-gray">{q.query}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {database.slowest_statements?.length > 0 && (
          <div>
            <p className="text-[10px] font-bold uppercase tracking-wider text-wellq-gray mb-1">{t('platform.infra.slowest')}</p>
            {database.slowest_statements.map((s, i) => (
              <p key={i} className="text-[10px] font-mono text-wellq-gray break-all">
                <span className="font-bold text-wellq-dark dark:text-white">{fmtNum(s.mean_ms)} ms</span> × {s.calls} — {s.query}
              </p>
            ))}
          </div>
        )}
      </div>
    );
  }

  if (node === 'frontend') return <p className="text-xs text-wellq-gray">{t('platform.infra.frontendInfo')}</p>;

  const key = { mongodb: 'mongodb', gemini: 'gemini', email: 'smtp', slack: 'slack' }[node];
  return (
    <p className="text-xs text-wellq-gray">
      {services[key] ? t('platform.infra.serviceOn') : t('platform.infra.serviceOff')} {t(`platform.infra.svcHint_${node}`)}
    </p>
  );
};

export const InfraTopologyPanel = () => {
  const { t } = useLanguage();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState('api');
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiFetch('/api/platform/telemetry/infrastructure');
      setData(res);
      setError(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(() => {
      if (document.visibilityState === 'visible') load();
    }, REFRESH_MS);
    return () => clearInterval(id);
  }, [load]);

  const statusOf = (id) => data?.topology?.nodes?.find((n) => n.id === id)?.status ?? 'unknown';

  return (
    <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }}
      className="bg-white dark:bg-wellq-dark rounded-2xl p-6 shadow-sm border border-wellq-gray/20 dark:border-wellq-gray/30">
      <div className="flex items-start justify-between gap-3 mb-4">
        <div className="flex items-start gap-3">
          <div className="w-10 h-10 rounded-xl flex items-center justify-center bg-wellq-cyan/10 ring-1 ring-wellq-cyan/20">
            <Network size={18} className="text-wellq-cyan" />
          </div>
          <div>
            <h3 className="font-bold text-wellq-dark dark:text-white text-base tracking-tight">{t('platform.infra.title')}</h3>
            <p className="text-xs text-wellq-gray mt-0.5">{t('platform.infra.subtitle')}</p>
          </div>
        </div>
        <button type="button" onClick={load} aria-label={t('platform.infra.refresh')} className="p-2 rounded-lg hover:bg-wellq-gray/10">
          <RefreshCw size={14} className={`text-wellq-gray ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {error && (
        <p className="flex items-center gap-2 text-sm text-red-500 mb-3"><AlertTriangle size={14} /> {t('platform.infra.errorLoad')}</p>
      )}

      {!data ? (
        <Skeleton className="h-56 w-full" />
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-5 gap-5">
          <div className="xl:col-span-3 overflow-x-auto">
            <svg viewBox="0 0 720 300" className="w-full min-w-[560px]" role="img" aria-label={t('platform.infra.diagramLabel')}>
              {data.topology.edges.map(([a, b]) => {
                const A = NODES[a]; const B = NODES[b];
                const off = statusOf(b) === 'off' || statusOf(a) === 'off';
                return (
                  <line key={`${a}-${b}`} x1={A.x} y1={A.y} x2={B.x} y2={B.y}
                    stroke={off ? '#cbd5e1' : '#94a3b8'} strokeWidth="1.5" strokeDasharray={off ? '4 4' : undefined} />
                );
              })}
              {Object.entries(NODES).map(([id, n]) => {
                const status = statusOf(id);
                const active = selected === id;
                return (
                  <g key={id} transform={`translate(${n.x - n.w / 2}, ${n.y - 20})`} onClick={() => setSelected(id)}
                    className="cursor-pointer" role="button" tabIndex={0}
                    onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') setSelected(id); }}>
                    <rect width={n.w} height="40" rx="10" fill={active ? 'rgba(6,182,212,0.12)' : 'rgba(148,163,184,0.08)'}
                      stroke={active ? '#06b6d4' : COLORS[status]} strokeWidth={active ? 2 : 1.5}
                      strokeDasharray={status === 'off' ? '4 3' : undefined} />
                    <circle cx="14" cy="20" r="5" fill={COLORS[status]} />
                    <text x="26" y="17" fontSize="12" fontWeight="700" className="fill-wellq-dark dark:fill-white">{t(`platform.infra.node_${id}`)}</text>
                    <text x="26" y="31" fontSize="10" className="fill-wellq-gray">{t(`platform.infra.status_${status}`)}</text>
                  </g>
                );
              })}
            </svg>
            <div className="flex flex-wrap gap-3 mt-2 text-[10px] text-wellq-gray">
              {['ok', 'warning', 'critical', 'idle', 'off'].map((s) => (
                <span key={s} className="flex items-center gap-1"><span className="w-2 h-2 rounded-full" style={{ background: COLORS[s] }} />{t(`platform.infra.status_${s}`)}</span>
              ))}
            </div>
          </div>
          <div className="xl:col-span-2">
            <p className="text-xs font-bold uppercase tracking-wider text-wellq-gray mb-2">{t(`platform.infra.node_${selected}`)}</p>
            <Detail node={selected} data={data} />
          </div>
        </div>
      )}
    </motion.div>
  );
};

export default InfraTopologyPanel;
