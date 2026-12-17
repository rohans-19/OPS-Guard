import React from "react";
import { createRoot } from "react-dom/client";
import ProjectShell from "./ProjectShell";
import "./style.css";
import "./dashboard.css";
import "./project.css";
createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ProjectShell />
  </React.StrictMode>,
);
