import React, { useState } from "react";
import { Lock, LogIn, UserPlus, X } from "lucide-react";
import { api, setStoredToken } from "../api";
import type { UserProfile } from "../types";

interface Props {
  open: boolean;
  required: boolean;
  onClose: () => void;
  onAuthenticated: (user: UserProfile) => void;
}

export const AuthModal: React.FC<Props> = ({ open, required, onClose, onAuthenticated }) => {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res =
        mode === "login"
          ? await api.login({ email: email.trim(), password })
          : await api.register({ email: email.trim(), full_name: fullName.trim(), password });
      setStoredToken(res.access_token);
      setPassword("");
      onAuthenticated(res.user);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Workspace Account"
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(3, 7, 18, 0.78)",
        backdropFilter: "blur(8px)",
        display: "grid",
        placeItems: "center",
        zIndex: 50,
        padding: "1rem",
      }}
    >
      <div className="glass-card stack" style={{ width: "100%", maxWidth: 420 }}>
        <div className="space-between">
          <div className="row" style={{ gap: "0.5rem" }}>
            <Lock size={17} color="#818cf8" />
            <h2 className="card-title" style={{ margin: 0 }}>
              {mode === "login" ? "Sign In to Workspace" : "Create Analyst Account"}
            </h2>
          </div>
          {!required && (
            <button type="button" className="btn btn-sm" onClick={onClose} aria-label="Close modal">
              <X size={14} />
            </button>
          )}
        </div>

        <div className="pill-tabs" style={{ alignSelf: "flex-start" }}>
          <button
            type="button"
            className={`pill-tab ${mode === "login" ? "active" : ""}`}
            onClick={() => setMode("login")}
          >
            <LogIn size={12} /> Sign In
          </button>
          <button
            type="button"
            className={`pill-tab ${mode === "register" ? "active" : ""}`}
            onClick={() => setMode("register")}
          >
            <UserPlus size={12} /> Register
          </button>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit} className="stack">
          {mode === "register" && (
            <div className="field">
              <label htmlFor="auth-name">Full Name</label>
              <input
                id="auth-name"
                required
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="Revanth Gowda"
              />
            </div>
          )}
          <div className="field">
            <label htmlFor="auth-email">Email</label>
            <input
              id="auth-email"
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="analyst@company.com"
            />
          </div>
          <div className="field">
            <label htmlFor="auth-password">Password</label>
            <input
              id="auth-password"
              type="password"
              required
              minLength={6}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Minimum 6 characters"
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? "Please wait..." : mode === "login" ? "Sign In" : "Create Account"}
          </button>
        </form>
      </div>
    </div>
  );
};
