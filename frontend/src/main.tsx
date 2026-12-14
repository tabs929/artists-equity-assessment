import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";

type Connection = "checking" | "connected" | "unavailable";

const connectionMessage: Record<Connection, string> = {
  checking: "Checking API connection…",
  connected: "API connected",
  unavailable: "API unavailable",
};

function App() {
  const [connection, setConnection] = useState<Connection>("checking");

  useEffect(() => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      setConnection("unavailable");
      controller.abort();
    }, 5000);

    async function checkConnection() {
      try {
        const response = await fetch("/api/health", {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok || (await response.json())?.status !== "ok") {
          throw new Error("Invalid health response");
        }
        if (!controller.signal.aborted) setConnection("connected");
      } catch {
        if (!controller.signal.aborted) setConnection("unavailable");
      } finally {
        window.clearTimeout(timeout);
      }
    }

    void checkConnection();
    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, []);

  return (
    <main>
      <p className="brand">Artists Equity</p>
      <h1>Camera Change Review</h1>
      <p className="connection" role="status" data-state={connection}>
        {connectionMessage[connection]}
      </p>
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
