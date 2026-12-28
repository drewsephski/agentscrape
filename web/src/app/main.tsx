import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Toaster } from "sonner";
import { App } from "./App";
import "./app.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
    <Toaster position="bottom-left" style={{ pointerEvents: "auto" }} toastOptions={{ style: { background: "#2b1230", color: "#fff", border: 0, fontSize: 15 } }} />
  </StrictMode>,
);
