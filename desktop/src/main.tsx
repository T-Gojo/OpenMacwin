import React from "react";
import ReactDOM from "react-dom/client";
import { getCurrentWindow } from "@tauri-apps/api/window";
import App from "./App";
import { api } from "./api";
import { bootAppearance } from "./appearance";
import "./styles.css";
import "./glass.css";

bootAppearance();

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);

// The window starts hidden so launch never flashes white; reveal it after the
// first frame, unless this was a start at login, which stays in the menu bar.
if ("__TAURI_INTERNALS__" in window) {
  api
    .launchedHidden()
    .catch(() => false)
    .then((hidden) => {
      if (!hidden) {
        requestAnimationFrame(() =>
          void getCurrentWindow()
            .show()
            .catch(() => {}),
        );
      }
    });
}
