import { api } from './client';

// Mirrors backend/routers/departments/reports.py — all routes are gated by
// require_op("view_finance_reports") on the backend. The mobile UI gate is a
// cosmetic mirror only; the backend remains the source of truth.

export type FinanceSnapshot = {
  report_date: string;
  business_date?: string;
  pending_ar: {
    total: number | null;
    complete?: boolean;
    by_currency?: Record<string, { total: number | null; '0-30_days': number | null; '30-60_days': number | null; '60_plus_days': number | null; overdue_invoices_count: number }>;
    overdue_breakdown: {
      '0-30_days': number | null;
      '30-60_days': number | null;
      '60_plus_days': number | null;
    };
    overdue_invoices_count: number;
  };
  todays_collections: {
    currency?: string;
    amount: number | null;
    payment_count: number;
    by_method?: Record<string, { amount: number | null; count: number }>;
    conversion_issue_count?: number;
  };
  mtd_collections: {
    currency?: string;
    amount: number | null;
    collection_rate_percentage: number | null;
    collection_rate_complete?: boolean;
    conversion_issue_count?: number;
  };
  accounting_invoices: {
    pending_count: number;
    pending_total: number | null;
    by_currency?: Record<string, number>;
  };
};

// GET /api/reports/finance-snapshot
export async function getFinanceSnapshot(): Promise<FinanceSnapshot> {
  return api.get<FinanceSnapshot>('/api/reports/finance-snapshot');
}

export type DailyFlash = {
  date: string;
  revenue: {
    basis?: string;
    adr_by_currency?: Record<string, number>;
    rev_par_by_currency?: Record<string, number>;
    posting_pending?: boolean;
  };
};

// Same posted-room KPI contract as the web Flash Report; never collected
// payments divided by occupancy, and never a client-side FX calculation.
export function getDailyFlash(date?: string): Promise<DailyFlash> {
  return api.get<DailyFlash>('/api/reports/daily-flash', { date_str: date });
}

export type RevenuePeriod = {
  start_date: string; end_date: string; revenue_basis?: string;
  currency?: string;
  currency_policy?: { missing_rate_count: number; complete: boolean };
  original_currency_breakdown?: Record<string, { total: number | null; verified_net: number | null }>;
  total_revenue_by_currency?: Record<string, number>;
  adr_by_currency?: Record<string, number>;
  rev_par_by_currency?: Record<string, number>;
};

// Server selects the 30-day window ending at the PMS business date.
export function getRevenuePeriod(): Promise<RevenuePeriod> {
  return api.get<RevenuePeriod>('/api/reports/revenue');
}

export type SegmentStat = {
  bookings: number;
  nights: number;
  revenue: number | null;
  adr: number | null;
  revenue_by_currency?: Record<string, number>;
  adr_by_currency?: Record<string, number>;
  invalid_amounts?: number;
};

export type MarketSegmentReport = {
  start_date: string;
  end_date: string;
  total_bookings: number;
  market_segments: Record<string, SegmentStat>;
  rate_types: Record<string, SegmentStat>;
};

// GET /api/reports/market-segment?start_date=&end_date=
export async function getMarketSegment(
  startDate: string,
  endDate: string,
): Promise<MarketSegmentReport> {
  return api.get<MarketSegmentReport>('/api/reports/market-segment', {
    start_date: startDate,
    end_date: endDate,
  });
}

export type CompanyAgingEntry = {
  currency?: string;
  company_id?: string;
  account_id?: string;
  unaged_balance?: number | null;
  company_name: string;
  corporate_code: string;
  total_balance: number | null;
  aging: {
    '0-7 days': number | null;
    '8-14 days': number | null;
    '15-30 days': number | null;
    '30+ days': number | null;
  };
  folio_count: number;
};

export type CompanyAgingReport = {
  report_date: string;
  total_ar: number | null;
  total_ar_by_currency?: Record<string, number | null>;
  complete?: boolean;
  aging_complete?: boolean;
  company_count: number;
  companies: CompanyAgingEntry[];
};

// GET /api/reports/company-aging
export async function getCompanyAging(): Promise<CompanyAgingReport> {
  return api.get<CompanyAgingReport>('/api/reports/company-aging');
}

// Format a Date into a local YYYY-MM-DD string (no timezone shift).
// The backend coerces date-only ISO strings to midnight, so YYYY-MM-DD is safe.
function fmtISO(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// Default market-segment window: first day of the current month → today.
export function currentMonthRange(): { start: string; end: string } {
  const now = new Date();
  return { start: fmtISO(new Date(now.getFullYear(), now.getMonth(), 1)), end: fmtISO(now) };
}

// Previous calendar month: first day → last day of last month.
export function lastMonthRange(): { start: string; end: string } {
  const now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth() - 1, 1);
  const end = new Date(now.getFullYear(), now.getMonth(), 0); // day 0 = last day of prev month
  return { start: fmtISO(start), end: fmtISO(end) };
}

// Rolling 30-day window ending today (inclusive).
export function last30DaysRange(): { start: string; end: string } {
  const now = new Date();
  const start = new Date(now);
  start.setDate(start.getDate() - 29);
  return { start: fmtISO(start), end: fmtISO(now) };
}

type ControlColumn = { key: string; label: string; detail?: boolean; money?: boolean };
export type ControlValue = string | number | boolean | null;
export type ControlData = {
  key: string; title: string; description: string; currency: string;
  rows: Record<string, ControlValue>[]; totals: Record<string, ControlValue>[];
  columns: ControlColumn[]; totals_columns: ControlColumn[];
  issues: string[]; departments: string[]; snapshot: string;
};

export function getControlCatalogue() {
  return api.get<{ business_date: string | null; reports: { key: string; title: string }[] }>('/api/reports/control');
}

export function getControlReport(key: string, start: string, end: string, department?: string) {
  return api.get<ControlData>(`/api/reports/control/${encodeURIComponent(key)}`, { start, end, department });
}
