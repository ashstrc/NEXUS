import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Dashboard } from "./Dashboard";
import { DistributedInspector } from "./DistributedInspector";
import { Inspector } from "./Inspector";
import "./style.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Dashboard><Inspector /><DistributedInspector /></Dashboard>
  </StrictMode>,
);
