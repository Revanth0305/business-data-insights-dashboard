import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { App } from "./App";

describe("Business Data Insights Dashboard UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders sidebar navigation, KPI cards, and handles section switching", async () => {
    const mockFetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/auth/config")) {
        return new Response(JSON.stringify({ auth_required: false }), { status: 200 });
      }
      if (url.endsWith("/api/assistant/status")) {
        return new Response(JSON.stringify({ available: false, provider: "deterministic", model: "rule-based" }), { status: 200 });
      }
      if (url.endsWith("/api/sources")) {
        return new Response(
          JSON.stringify([
            {
              id: "src-1",
              name: "Karnataka Leads",
              source_type: "csv",
              status: "ready",
              error_message: null,
              original_filename: "leads.csv",
              file_size_bytes: 1024,
              pg_host: null,
              pg_port: null,
              pg_database: null,
              pg_username: null,
              pg_sslmode: null,
              pg_allowed_schemas: [],
              pg_allowed_tables: [],
              pg_available_tables: [],
              pg_relationships: [],
              selected_table: null,
              row_count: 493,
              column_count: 3,
              columns_metadata: [
                { name: "company", inferred_type: "string", nullable: false, missing_count: 0, missing_pct: 0, distinct_count: 493, sample_values: ["Acme"], top_values: [], warnings: [] },
                { name: "address", inferred_type: "string", nullable: false, missing_count: 0, missing_pct: 0, distinct_count: 493, sample_values: ["MG Road, Bangalore"], top_values: [], warnings: [] },
                { name: "revenue", inferred_type: "float", nullable: false, missing_count: 0, missing_pct: 0, distinct_count: 50, sample_values: [1200], top_values: [], warnings: [] },
              ],
              preview_rows: [{ company: "Acme", address: "MG Road, Bangalore", revenue: 1200 }],
              preparation_notes: ["Trimmed whitespace."],
              preparation_rules: { drop_columns: [], rename_columns: {}, fill_missing: {}, deduplicate: false },
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
              expires_at: null,
            },
          ]),
          { status: 200 }
        );
      }
      if (url.includes("/api/sources/src-1/overview")) {
        const isSliced = url.includes("filter_val=Bangalore");
        return new Response(
          JSON.stringify({
            source_id: "src-1",
            total_rows: isSliced ? 60 : 493,
            total_columns: 3,
            completeness_pct: 100,
            type_counts: { numeric: 1, datetime: 0, text: 2, boolean: 0, other: 0 },
            primary_chart: null,
            chart_columns: [],
            chart_rows: [],
            chart_caption: "",
            breakdown_title: "Top Locations (address)",
            breakdown_column: "address",
            breakdown_mode: "contains",
            breakdown_items: [{ label: "Bangalore", count: 70, pct: 60 }],
            auto_insights: [],
            kpi_sparklines: { records: [20, 45, 70, 100], columns: [100, 100, 100] },
            health_bars: [85, 92, 100],
            active_filter: isSliced ? "address = Bangalore" : null,
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/questions/ask")) {
        return new Response(
          JSON.stringify({
            id: "q-1",
            source_id: "src-1",
            target_table: null,
            question: 'Locate all records where address contains "Bangalore"',
            status: "answered",
            clarification_prompt: null,
            summary: "Found 60 matching rows.",
            generated_sql: "-- filter",
            query_explanation: "Filtered address",
            columns: ["company", "address", "revenue"],
            rows: [{ company: "Acme", address: "MG Road, Bangalore", revenue: 1200 }],
            row_count: 60,
            truncated: false,
            chart_config: null,
            lineage: null,
            ai_assisted: false,
            ai_summary: null,
            execution_ms: 8,
            error_message: null,
            created_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/questions")) return new Response("[]", { status: 200 });
      if (url.includes("/api/reports")) return new Response("[]", { status: 200 });
      if (url.includes("/api/jobs/schedules")) return new Response("[]", { status: 200 });
      if (url.includes("/api/jobs/backups")) return new Response("[]", { status: 200 });
      if (url.includes("/api/jobs")) return new Response("[]", { status: 200 });
      return new Response("{}", { status: 200 });
    });

    vi.stubGlobal("fetch", mockFetch);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Good .* · Karnataka Leads/i)).toBeInTheDocument();
    });
    expect(screen.getByText("493")).toBeInTheDocument();
    expect(screen.getAllByText("100%").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Local Engine")).toBeInTheDocument();

    // Cross-filtering a breakdown slice updates KPI strip
    const bangaloreBar = await screen.findByText("Bangalore");
    fireEvent.click(bangaloreBar);
    await waitFor(() => {
      expect(screen.getByText("Sliced Records")).toBeInTheDocument();
      expect(screen.getByText(/Active Slice: address = "Bangalore"/i)).toBeInTheDocument();
    });
    expect(screen.getAllByText("60").length).toBeGreaterThanOrEqual(1);

    // Switch to Saved Reports
    fireEvent.click(screen.getByRole("button", { name: /Saved Reports/i }));
    await waitFor(() => {
      expect(screen.getByText("Saved Reports & Exports")).toBeInTheDocument();
    });

    // Switch to Executive Board
    fireEvent.click(screen.getByRole("button", { name: /Executive Board/i }));
    await waitFor(() => {
      expect(screen.getByText("Pinned Executive Board")).toBeInTheDocument();
    });

    // Switch to Background Jobs
    fireEvent.click(screen.getByRole("button", { name: /Background Jobs/i }));
    await waitFor(() => {
      expect(screen.getByText(/Scheduled Backups & Refreshes/i)).toBeInTheDocument();
    });
  });
});
