import React from "react";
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
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { ChartConfig } from "../types";

const PALETTE = ["#1d4ed8", "#0f766e", "#b45309", "#7c3aed", "#be123c", "#0369a1"];

interface Props {
  config: ChartConfig | null;
  rows: Record<string, unknown>[];
  sourceLabel?: string;
}

export const ChartRenderer: React.FC<Props> = ({ config, rows, sourceLabel }) => {
  if (!config || rows.length < 2) {
    return null;
  }

  return (
    <section aria-label={config.title} className="card" style={{ background: "#fafcff" }}>
      <div className="space-between" style={{ marginBottom: "0.75rem" }}>
        <div>
          <h4 style={{ margin: 0 }}>{config.title}</h4>
          <span className="muted">
            {sourceLabel ? `Source: ${sourceLabel} • ` : ""}
            Axes: {config.x_label} vs {config.y_label}
          </span>
        </div>
      </div>
      <div style={{ width: "100%", height: 320 }}>
        <ResponsiveContainer width="100%" height="100%">
          {config.chart_type === "line" ? (
            <LineChart data={rows} margin={{ top: 10, right: 20, left: 10, bottom: 25 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey={config.x_key} stroke="#334155" fontSize={12} />
              <YAxis stroke="#334155" fontSize={12} />
              <Tooltip />
              <Legend />
              {config.series.map((s, idx) => (
                <Line
                  key={s.data_key}
                  type="monotone"
                  dataKey={s.data_key}
                  name={s.label}
                  stroke={PALETTE[idx % PALETTE.length]}
                  strokeWidth={2.5}
                  dot={{ r: 3 }}
                />
              ))}
            </LineChart>
          ) : config.chart_type === "area" ? (
            <AreaChart data={rows} margin={{ top: 10, right: 20, left: 10, bottom: 25 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey={config.x_key} stroke="#334155" fontSize={12} />
              <YAxis stroke="#334155" fontSize={12} />
              <Tooltip />
              <Legend />
              {config.series.map((s, idx) => (
                <Area
                  key={s.data_key}
                  type="monotone"
                  dataKey={s.data_key}
                  name={s.label}
                  stroke={PALETTE[idx % PALETTE.length]}
                  fill={PALETTE[idx % PALETTE.length]}
                  fillOpacity={0.2}
                />
              ))}
            </AreaChart>
          ) : config.chart_type === "pie" && config.series.length === 1 ? (
            <PieChart>
              <Tooltip />
              <Legend />
              <Pie
                data={rows}
                dataKey={config.series[0].data_key}
                nameKey={config.x_key}
                cx="50%"
                cy="50%"
                outerRadius={110}
                label
              >
                {rows.map((_, idx) => (
                  <Cell key={idx} fill={PALETTE[idx % PALETTE.length]} />
                ))}
              </Pie>
            </PieChart>
          ) : (
            <BarChart data={rows} margin={{ top: 10, right: 20, left: 10, bottom: 25 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey={config.x_key} stroke="#334155" fontSize={12} />
              <YAxis stroke="#334155" fontSize={12} />
              <Tooltip />
              <Legend />
              {config.series.map((s, idx) => (
                <Bar
                  key={s.data_key}
                  dataKey={s.data_key}
                  name={s.label}
                  fill={PALETTE[idx % PALETTE.length]}
                  radius={[4, 4, 0, 0]}
                />
              ))}
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
    </section>
  );
};
