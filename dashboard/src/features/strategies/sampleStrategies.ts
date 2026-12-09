import type { Strategy } from "./strategiesApi";

export const sampleStrategies: Strategy[] = [
  {
    id: "balanced-60-40",
    name: "Balanced 60/40",
    status: "paper",
    summary: "Holds US stocks and long Treasuries at fixed weights.",
    mandate: {
      objective: "Steady growth with smaller drawdowns than an all-stock portfolio.",
      universe: ["SPY", "TLT"],
      benchmark_symbol: "SPY",
      rebalance: "Monthly, first session",
      limits: [
        { label: "Max position weight", value: "60%" },
        { label: "Max gross exposure", value: "100%" },
        { label: "Drawdown stop", value: "-15%" },
      ],
    },
  },
  {
    id: "momentum-rotation",
    name: "Momentum rotation",
    status: "research",
    summary: "Each month holds the two ETFs with the strongest three-month return.",
    mandate: {
      objective: "Follow the strongest asset classes and step aside from the weakest.",
      universe: ["EFA", "GLD", "QQQ", "SPY", "TLT"],
      benchmark_symbol: "SPY",
      rebalance: "Monthly, first session",
      limits: [
        { label: "Max position weight", value: "50%" },
        { label: "Max gross exposure", value: "100%" },
        { label: "Drawdown stop", value: "-20%" },
      ],
    },
  },
  {
    id: "gold-hedge",
    name: "Gold hedge overlay",
    status: "research",
    summary: "Adds gold when stocks and bonds fall together.",
    mandate: {
      objective: "Cushion losses in months when both stocks and bonds decline.",
      universe: ["GLD", "SPY", "TLT"],
      benchmark_symbol: "SPY",
      rebalance: "Weekly, first session",
      limits: [
        { label: "Max position weight", value: "25%" },
        { label: "Max gross exposure", value: "100%" },
        { label: "Drawdown stop", value: "-10%" },
      ],
    },
  },
];
