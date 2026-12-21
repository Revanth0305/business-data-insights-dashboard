import React, { useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ReferenceDot,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { ChartConfig } from "../types";

const PALETTE = ["#818cf8", "#22d3ee", "#34d399", "#fbbf24", "#fb7185", "#c084fc"];

interface Props {
  config: ChartConfig | null;
  rows: Record<string, unknown>[];
  sourceLabel?: string;
  badgeLabel?: string;
  height?: number;
  activeSliceValue?: string | null;
  onSliceSelect?: (value: string) => void;
}

export const ChartRenderer: React.FC<Props> = ({
  config,
  rows,
  sourceLabel,
  badgeLabel,
  height = 295,
  activeSliceValue,
  onSliceSelect,
}) => {
  const [overrideType, setOverrideType] = useState<"auto" | "area" | "bar" | "line">("auto");

  if (!config || rows.length < 2) {
    return null;
  }

  const activeType = overrideType === "auto" ? config.chart_type : overrideType;

  // Compute peak point for Area/Line annotation
  const primarySeriesKey = config.series[0]?.data_key;
  let peakRow: Record<string, unknown> | null = null;
  if (primarySeriesKey && (activeType === "area" || activeType === "line")) {
    let bestVal = -Infinity;
    for (const r of rows) {
      const v = Number(r[primarySeriesKey]);
      if (Number.isFinite(v) && v > bestVal) {
        bestVal = v;
        peakRow = r;
      }
    }
  }

  const tooltipStyle = {
    backgroundColor: "#0f172a",
    border: "1px solid rgba(148, 163, 184, 0.25)",
    borderRadius: "10px",
    color: "#f8fafc",
    fontSize: "0.82rem",
  };

  const handleBarClick = (entry: Record<string, unknown>) => {
    if (!onSliceSelect) return;
    const val = entry?.[config.x_key];
    if (val !== undefined && val !== null) {
      onSliceSelect(String(val));
    }
  };

  return (
    <section aria-label={config.title} className="stack" style={{ gap: "0.65rem" }}>
      <div className="space-between">
        <div>
          <div className="row" style={{ gap: "0.5rem" }}>
            <h3 className="card-title" style={{ margin: 0 }}>{config.title}</h3>
            {badgeLabel && <span className="badge badge-queued">{badgeLabel}</span>}
          </div>
          <span className="muted" style={{ fontSize: "0.78rem" }}>
            {sourceLabel ? `${sourceLabel} · ` : ""}
            {config.x_label} vs {config.y_label}
            {onSliceSelect && (activeType === "bar" || activeType === "pie") ? " · Click any bar to filter" : ""}
          </span>
        </div>

        <div className="pill-tabs" role="group" aria-label="Chart display type">
          {(["auto", "area", "bar", "line"] as const).map((t) => (
            <button
              key={t}
              type="button"
              className={`pill-tab ${overrideType === t ? "active" : ""}`}
              onClick={() => setOverrideType(t)}
            >
              {t === "auto" ? "Auto" : t[0].toUpperCase() + t.slice(1)}
            </button>
          ))}
        </div>
      </div>

      <div style={{ width: "100%", height }}>
        <ResponsiveContainer width="100%" height="100%">
          {activeType === "line" ? (
            <LineChart data={rows} margin={{ top: 18, right: 20, left: 0, bottom: 18 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.12)" />
              <XAxis dataKey={config.x_key} stroke="#94a3b8" fontSize={11} tickLine={false} />
              <YAxis stroke="#94a3b8" fontSize={11} tickLine={false} />
              <Tooltip contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: "12px", color: "#cbd5e1" }} />
              {config.series.map((s, idx) => (
                <Line
                  key={s.data_key}
                  type="monotone"
                  dataKey={s.data_key}
                  name={s.label}
                  stroke={PALETTE[idx % PALETTE.length]}
                  strokeWidth={2.6}
                  dot={{ r: 3.5, fill: PALETTE[idx % PALETTE.length] }}
                  activeDot={{ r: 6 }}
                />
              ))}
              {peakRow && primarySeriesKey && (
                <ReferenceDot
                  x={String(peakRow[config.x_key])}
                  y={Number(peakRow[primarySeriesKey])}
                  r={5}
                  fill="#22d3ee"
                  stroke="#f8fafc"
                  strokeWidth={2}
                  label={{
                    value: `Peak: ${Number(peakRow[primarySeriesKey]).toLocaleString()}`,
                    position: "top",
                    fill: "#a5f3fc",
                    fontSize: 11,
                  }}
                />
              )}
            </LineChart>
          ) : activeType === "area" ? (
            <AreaChart data={rows} margin={{ top: 18, right: 20, left: 0, bottom: 18 }}>
              <defs>
                {config.series.map((s, idx) => {
                  const color = PALETTE[idx % PALETTE.length];
                  return (
                    <linearGradient key={s.data_key} id={`grad-${idx}`} x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor={color} stopOpacity={0.48} />
                      <stop offset="95%" stopColor={color} stopOpacity={0.02} />
                    </linearGradient>
                  );
                })}
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.12)" />
              <XAxis dataKey={config.x_key} stroke="#94a3b8" fontSize={11} tickLine={false} />
              <YAxis stroke="#94a3b8" fontSize={11} tickLine={false} />
              <Tooltip contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: "12px", color: "#cbd5e1" }} />
              {config.series.map((s, idx) => (
                <Area
                  key={s.data_key}
                  type="monotone"
                  dataKey={s.data_key}
                  name={s.label}
                  stroke={PALETTE[idx % PALETTE.length]}
                  strokeWidth={2.5}
                  fill={`url(#grad-${idx})`}
                />
              ))}
              {peakRow && primarySeriesKey && (
                <ReferenceDot
                  x={String(peakRow[config.x_key])}
                  y={Number(peakRow[primarySeriesKey])}
                  r={5}
                  fill="#22d3ee"
                  stroke="#f8fafc"
                  strokeWidth={2}
                  label={{
                    value: `Peak: ${Number(peakRow[primarySeriesKey]).toLocaleString()}`,
                    position: "top",
                    fill: "#a5f3fc",
                    fontSize: 11,
                  }}
                />
              )}
            </AreaChart>
          ) : activeType === "pie" && config.series.length === 1 ? (
            <PieChart>
              <Tooltip contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: "12px", color: "#cbd5e1" }} />
              <Pie
                data={rows}
                dataKey={config.series[0].data_key}
                nameKey={config.x_key}
                cx="50%"
                cy="50%"
                innerRadius={56}
                outerRadius={104}
                paddingAngle={3}
                label={{ fill: "#e2e8f0", fontSize: 11 }}
                onClick={(entry) => handleBarClick(entry as Record<string, unknown>)}
                style={{ cursor: onSliceSelect ? "pointer" : "default" }}
              >
                {rows.map((r, idx) => {
                  const isDimmed = activeSliceValue && String(r[config.x_key]) !== activeSliceValue;
                  return (
                    <Cell
                      key={idx}
                      fill={PALETTE[idx % PALETTE.length]}
                      fillOpacity={isDimmed ? 0.35 : 1}
                    />
                  );
                })}
              </Pie>
            </PieChart>
          ) : (
            <BarChart data={rows} margin={{ top: 10, right: 16, left: 0, bottom: 18 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.12)" />
              <XAxis dataKey={config.x_key} stroke="#94a3b8" fontSize={11} tickLine={false} />
              <YAxis stroke="#94a3b8" fontSize={11} tickLine={false} />
              <Tooltip contentStyle={tooltipStyle} cursor={{ fill: "rgba(129, 140, 248, 0.08)" }} />
              <Legend wrapperStyle={{ fontSize: "12px", color: "#cbd5e1" }} />
              {config.series.map((s, idx) => (
                <Bar
                  key={s.data_key}
                  dataKey={s.data_key}
                  name={s.label}
                  fill={PALETTE[idx % PALETTE.length]}
                  radius={[6, 6, 0, 0]}
                  onClick={(entry) => handleBarClick(entry as Record<string, unknown>)}
                  style={{ cursor: onSliceSelect ? "pointer" : "default" }}
                >
                  {rows.map((r, cIdx) => {
                    const isDimmed = activeSliceValue && String(r[config.x_key]) !== activeSliceValue;
                    return (
                      <Cell
                        key={cIdx}
                        fill={PALETTE[idx % PALETTE.length]}
                        fillOpacity={isDimmed ? 0.35 : 1}
                      />
                    );
                  })}
                </Bar>
              ))}
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
    </section>
  );
};
