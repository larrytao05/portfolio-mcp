import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { SignInGate } from "./components/SignInGate";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <SignInGate>
      <App />
    </SignInGate>
  </StrictMode>,
);
