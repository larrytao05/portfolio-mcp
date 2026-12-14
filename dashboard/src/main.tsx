import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ClerkProvider } from "@clerk/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { App } from "./App";
import { ClerkGate } from "./components/ClerkGate";
import { OwnerGate } from "./components/OwnerGate";
import "./styles.css";

const publishableKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY;

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {publishableKey ? (
      <ClerkProvider publishableKey={publishableKey}>
        <ClerkGate>
          <App />
        </ClerkGate>
      </ClerkProvider>
    ) : (
      <QueryClientProvider client={new QueryClient()}>
        <OwnerGate>
          <App />
        </OwnerGate>
      </QueryClientProvider>
    )}
  </StrictMode>,
);
