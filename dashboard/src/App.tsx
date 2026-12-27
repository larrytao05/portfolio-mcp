import { Fragment, useEffect, useState, type ReactNode } from "react";
import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  getAccounts,
  getConnections,
  type PortfolioScope,
  getHealth,
  getLatestRefresh,
  getTradingStatus,
  getOverview,
  getOverviewHistory,
  refreshPortfolio,
} from "./api/client";
import { AccountControl } from "./components/AccountControl";
import { ActivitySection } from "./features/activity/ActivitySection";
import { BotTokensPanel } from "./features/desk/BotTokensPanel";
import { ConnectionsSection } from "./features/connections/ConnectionsSection";
import { AccountsSection } from "./features/accounts/AccountsSection";
import { MarketDataSection } from "./features/market-data/MarketDataSection";
import { PositionsSection } from "./features/positions/PositionsSection";
import { OrdersSection } from "./features/orders/OrdersSection";
import { OverviewSection } from "./features/overview/OverviewSection";
import { PerformanceSection } from "./features/performance/PerformanceSection";
import { ResearchSection } from "./features/research/ResearchSection";
import { StrategiesSection } from "./features/strategies/StrategiesSection";
import { RecordStrip } from "./features/record/RecordStrip";
import { ExecutionStatus, TradeSection, TradingSettingsPanel } from "./features/trading/TradingPanels";

const PAGE_GROUPS = [
  ["Portfolio", [["overview", "Overview"], ["positions", "Positions"], ["accounts", "Accounts"], ["activity", "Activity"]]],
  ["Trading", [["trade", "Trade"], ["orders", "Orders"], ["market-data", "Market data"]]],
  ["Desk", [["strategies", "Strategies"], ["research", "Research"], ["performance", "Performance"]]],
  ["Setup", [["connections", "Connections"], ["settings", "Settings"]]],
] as const;

type PageId = (typeof PAGE_GROUPS)[number][1][number][0];

const PAGE_IDS: readonly string[] = PAGE_GROUPS.flatMap(([, pages]) => pages.map(([id]) => id));

function currentPage(): PageId {
  const id = window.location.hash.slice(1);
  return PAGE_IDS.includes(id) ? (id as PageId) : "overview";
}

function usePage() {
  const [page, setPage] = useState(currentPage);
  const [visited, setVisited] = useState<ReadonlySet<PageId>>(() => new Set([page]));
  useEffect(() => {
    const update = () => {
      const next = currentPage();
      setPage(next);
      setVisited((seen) => (seen.has(next) ? seen : new Set(seen).add(next)));
      window.scrollTo?.(0, 0);
    };
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  return { page, visited };
}

function Navigation({ page }: { page: PageId }) {
  return (
    <nav aria-label="Primary navigation">
      {PAGE_GROUPS.map(([group, pages]) => (
        <Fragment key={group}>
          <span className="nav-group">{group}</span>
          {pages.map(([id, label]) => (
            <a key={id} href={`#${id}`} aria-current={page === id ? "page" : undefined}>
              {label}
            </a>
          ))}
        </Fragment>
      ))}
    </nav>
  );
}

export function App() {
  const queryClient = useQueryClient();
  const { page, visited } = usePage();
  const renderPage = (id: PageId, children: () => ReactNode) =>
    visited.has(id) && (
      <div className="page" data-page={id} hidden={page !== id}>
        {children()}
      </div>
    );
  const health = useQuery({ queryKey: ["health"], queryFn: getHealth });
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: getAccounts });
  const latestRefresh = useQuery({
    queryKey: ["refreshes", "latest"],
    queryFn: getLatestRefresh,
  });
  const tradingStatus = useQuery({ queryKey: ["trading", "status"], queryFn: getTradingStatus });
  const connections = useQuery({ queryKey: ["connections"], queryFn: getConnections });
  const [chosenScope, setChosenScope] = useState<PortfolioScope | null>(null);
  const shown = (connections.data?.accounts ?? []).filter((account) => account.active && account.included);
  const scopeOf = (environment?: string): PortfolioScope =>
    environment === "paper" ? "paper" : environment === "fixture" ? "sample" : "real";
  const present = new Set(shown.map((account) => scopeOf(account.environment)));
  const scopes = (["real", "paper", "sample"] as const).filter((option) => option !== "sample" || present.has("sample"));
  const scope: PortfolioScope = chosenScope ?? scopes.find((option) => present.has(option)) ?? "real";
  const tradable = (accounts.data?.accounts ?? []).filter((account) => !account.read_only);
  const overviewQuery = useQuery({
    queryKey: ["overview", scope],
    queryFn: () => getOverview(scope),
  });
  const overviewHistoryQuery = useQuery({
    queryKey: ["overview", "history", scope],
    queryFn: () => getOverviewHistory(scope),
  });
  const refresh = useMutation({
    mutationFn: refreshPortfolio,
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["accounts"] }),
        queryClient.invalidateQueries({ queryKey: ["connections"] }),
        queryClient.invalidateQueries({ queryKey: ["refreshes"] }),
        queryClient.invalidateQueries({ queryKey: ["activity"] }),
        queryClient.invalidateQueries({ queryKey: ["overview"] }),
        queryClient.invalidateQueries({ queryKey: ["trading", "status"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
        queryClient.invalidateQueries({ queryKey: ["order-audit"] }),
        queryClient.invalidateQueries({ queryKey: ["performance"] }),
      ]);
    },
  });
  const shownRefresh = refresh.data?.refresh ?? latestRefresh.data?.refresh;
  return (
    <div className="app-shell">
      <aside className="side-rail">
        <a className="wordmark" href="#overview">
          <span className="wordmark-mark">P</span>
          <span>
            Portfolio
            <br />
            <em>record</em>
          </span>
        </a>
        <Navigation page={page} />
        <AccountControl />
        <div className="rail-footer">
          <span
            className={`connection-dot ${health.isError ? "connection-error" : health.isPending ? "connection-pending" : ""}`}
            aria-hidden="true"
          />{" "}
          API{" "}
          {health.isPending
            ? "checking"
            : health.isError
              ? "unavailable"
              : (health.data?.status ?? "unavailable")}
        </div>
      </aside>
      <main id="top" className="main-content">
        <header className="page-header">
          <h1>Portfolio Dashboard</h1>
          <button
            className="refresh-button"
            disabled={refresh.isPending}
            onClick={() => refresh.mutate()}
            type="button"
          >
            <span aria-hidden="true">↻</span>
            {refresh.isPending ? "Refreshing…" : "Refresh portfolio"}
          </button>
        </header>
        {shownRefresh?.warnings.map((w) => (
          <p
            className={
              shownRefresh.status === "failed" ? "inline-alert" : "stale-note"
            }
            key={w}
            role="alert"
          >
            {w}
          </p>
        ))}
        {(refresh.isError || refresh.data?.refresh.status === "failed") && (
          <p className="inline-alert" role="alert">
            Refresh failed. Your saved data is unchanged.
          </p>
        )}
        {renderPage("overview", () => (
          <>
            <RecordStrip
              refresh={shownRefresh}
              accounts={accounts.data?.accounts}
              loading={latestRefresh.isPending || accounts.isPending}
              unavailable={latestRefresh.isError || accounts.isError}
            />
            <div className="scope-switch" role="group" aria-label="Portfolio view">
              {scopes.map((option) => (
                <button key={option} type="button" aria-pressed={scope === option} onClick={() => setChosenScope(option)}>
                  {{ real: "Real portfolio", paper: "Paper desk", sample: "Sample data" }[option]}
                </button>
              ))}
              <span className="muted">
                {{
                  real: "Read-only tracking of connected real accounts. Paper and sample money is not included.",
                  paper: "Simulated paper accounts only. Real balances are not included.",
                  sample: "Built-in sample accounts only. This is not real or paper money.",
                }[scope]}
              </span>
            </div>
            <OverviewSection
              overview={overviewQuery.data?.overview}
              history={overviewHistoryQuery.data?.history ?? overviewQuery.data?.overview.history}
              loading={overviewQuery.isPending}
              error={overviewQuery.isError}
              historyLoading={overviewHistoryQuery.isPending}
              historyError={overviewHistoryQuery.isError}
              emptyMessage={connections.data && !present.has(scope) && present.size > 0
                ? { real: "No real accounts are connected, so this view is empty.", paper: "No paper accounts are connected, so this view is empty.", sample: "No sample accounts are connected, so this view is empty." }[scope]
                : undefined}
            />
          </>
        ))}
        {renderPage("positions", () => (
          <PositionsSection accounts={accounts.data?.accounts} loading={accounts.isPending} error={accounts.isError} />
        ))}
        {renderPage("accounts", () => (
          <AccountsSection
            accounts={accounts.data?.accounts}
            capabilities={tradingStatus.data?.accounts}
            loading={accounts.isPending}
            error={accounts.isError}
          />
        ))}
        {renderPage("activity", () => <ActivitySection accounts={accounts.data?.accounts ?? []} />)}
        {renderPage("trade", () => <TradeSection accounts={tradable} />)}
        {renderPage("orders", () => <OrdersSection accounts={accounts.data?.accounts ?? []} />)}
        {renderPage("market-data", () => <MarketDataSection accounts={accounts.data?.accounts ?? []} />)}
        {renderPage("strategies", () => <StrategiesSection />)}
        {renderPage("research", () => <ResearchSection />)}
        {renderPage("performance", () => <PerformanceSection />)}
        {renderPage("connections", () => <ConnectionsSection />)}
        {renderPage("settings", () => (
          <>
            <ExecutionStatus status={tradingStatus.data} loading={tradingStatus.isPending} unavailable={tradingStatus.isError} />
            <TradingSettingsPanel />
            <BotTokensPanel />
          </>
        ))}
      </main>
    </div>
  );
}
