import { useEffect, useRef, useState } from "react";
import { api, connect } from "./api";

// The Jarvis control room: MausBot's Live call (state, controls, captions), the work in progress across bots,
// and the brain's status. Captions are what MausBot saves during a call: what you asked, its steps, its answer.

interface Caption { who: string; text: string; at: number }
interface Job { bot: string; topic: string; state: string; seconds: number }
interface CallState { on: boolean; pending: boolean; muted: boolean; name: string }

// Only for the design preview (VITE_PREVIEW_DEMO=1 on the dev server); never set in a build.
const DEMO = Boolean((import.meta as any).env?.VITE_PREVIEW_DEMO);

export default function JarvisPanel(p: { brainApp: string; brainReady: boolean }) {
  const [call, setCall] = useState<CallState>({ on: false, pending: false, muted: false, name: "Jarvis" });
  const [since, setSince] = useState<number | null>(null);
  const [now, setNow] = useState(Date.now());
  const [captions, setCaptions] = useState<Caption[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [team, setTeam] = useState<string[]>(["Jarvis"]);
  const [busy, setBusy] = useState(false);
  const logRef = useRef<HTMLDivElement>(null);

  const load = async () => {
    try {
      const c: CallState = await api("/call");
      setCall(c);
      setSince((s) => (c.on ? s ?? Date.now() : null));
      const j = await api("/jobs");
      setJobs(j.jobs || []);
      setTeam(j.team?.connected || ["Jarvis"]);
    } catch { /* the header shows when Spidey is offline */ }
  };

  useEffect(() => {
    if (DEMO) return seedDemo(setCall, setSince, setCaptions, setJobs, setTeam);
    load();
    const poll = window.setInterval(load, 5000);
    const stop = connect((ev) => {
      if (ev.type === "live") {
        setCall((c) => ({ ...c, on: Boolean(ev.on), pending: Boolean(ev.pending), muted: Boolean(ev.muted) }));
        setSince((s) => (ev.on ? s ?? Date.now() : null));
      } else if (ev.type === "call_caption") {
        setCaptions((prev) => [...prev.slice(-150), { who: ev.who, text: ev.text, at: Date.now() }]);
      } else if (ev.type === "jobs") {
        setJobs(ev.jobs || []);
      }
    }, () => {});
    return () => { window.clearInterval(poll); stop(); };
  }, []);

  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, []);
  useEffect(() => { logRef.current?.scrollTo(0, 1e9); }, [captions]);

  const act = async (path: string, body?: object) => {
    setBusy(true);
    try { await api(path, "POST", body); await load(); } finally { setBusy(false); }
  };

  const phase = call.pending ? "connecting" : !call.on ? "off" : call.muted ? "muted" : "live";
  const clock = since && call.on ? fmt(Math.floor((now - since) / 1000)) : "";
  const brain = !p.brainReady ? ["warn", "Not set up"] : p.brainApp === "starting" ? ["warn", "Starting"]
    : ["failed", "not_installed", "off", "remote"].includes(p.brainApp) ? ["bad", "Offline"] : ["ok", "Ready"];

  return (
    <div className="jv">
      <section className="card jv-call">
        <div className={`jv-ring ${phase}`} aria-hidden="true">
          <span>{phase === "connecting" ? "Connecting" : phase === "off" ? "Off" : clock}</span>
        </div>
        <div className="jv-call-head">
          <h2>Call with {call.name}</h2>
          <p className={`jv-phase ${phase}`}>
            {{ off: "No call right now", connecting: "Starting MausBot's call…", live: "Listening to you", muted: "Your mic is muted" }[phase]}
          </p>
        </div>
        <div className="jv-actions">
          {!call.on && !call.pending && (
            <button className="primary jv-btn" disabled={busy} onClick={() => act("/live/start")}>Start call</button>
          )}
          {(call.on || call.pending) && (
            <button className="danger jv-btn" disabled={busy} onClick={() => act("/live/end")}>Hang up</button>
          )}
          {call.on && (
            <button className="jv-btn" disabled={busy} onClick={() => act("/live/mute", { action: "toggle" })}>
              {call.muted ? "Unmute mic" : "Mute mic"}
            </button>
          )}
        </div>
        <ul className="jv-keys">
          <li><span><kbd>Ctrl</kbd><kbd>Alt</kbd><kbd>J</kbd></span>Start or end the call</li>
          <li><span>hold <kbd>Ctrl</kbd><kbd>A</kbd></span>Talk while held</li>
          <li><span><kbd>Ctrl</kbd> then <kbd>Win</kbd></span>Mute or unmute</li>
        </ul>
      </section>

      <section className="card jv-captions">
        <div className="card-head">
          <h2>Live captions</h2>
          {captions.length > 0 && <button className="small" onClick={() => setCaptions([])}>Clear</button>}
        </div>
        <div className="jv-log" ref={logRef}>
          {captions.length === 0 && (
            <p className="empty">During a call, what you ask, each step {call.name} takes and its answer appear here.</p>
          )}
          {captions.map((c, i) => (
            c.who === "step"
              ? <div key={i} className="jv-step"><i />{c.text}</div>
              : <div key={i} className={`jv-line ${c.who === "you" ? "you" : "bot"}`}>
                  <span className="who">{c.who === "you" ? "You" : c.who}</span>
                  <p>{c.text}</p>
                </div>
          ))}
        </div>
      </section>

      <aside className="jv-side">
        <section className="card">
          <h2>Work in progress</h2>
          {jobs.length === 0 && <p className="empty">Nothing running.</p>}
          <ul className="jv-jobs">
            {jobs.map((j, i) => (
              <li key={i}>
                <div><b>{j.topic}</b><small>{j.bot} · {ago(j.seconds)}</small></div>
                <span className={`jv-tag ${j.state === "needs_approval" ? "ask" : "run"}`}>
                  {j.state === "needs_approval" ? "Needs your OK" : "Working"}
                </span>
              </li>
            ))}
          </ul>
        </section>
        <section className="card">
          <h2>MausBot</h2>
          <dl className="jv-facts">
            <dt>Brain</dt><dd className={brain[0]}>{brain[1]}</dd>
            <dt>Connected bots</dt><dd>{team.join(", ")}</dd>
            <dt>Approvals</dt><dd>In MausBot's window</dd>
          </dl>
        </section>
      </aside>
    </div>
  );
}

function fmt(s: number) {
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}

function ago(s: number) {
  return s < 60 ? "just now" : s < 120 ? "1 min" : `${Math.floor(s / 60)} min`;
}

function seedDemo(setCall: any, setSince: any, setCaptions: any, setJobs: any, setTeam: any) {
  const t = Date.now();
  setCall({ on: true, pending: false, muted: false, name: "Jarvis" });
  setSince(t - 134_000);
  setCaptions([
    { who: "you", text: "What's on my calendar this afternoon?", at: t },
    { who: "step", text: "checking your calendar", at: t },
    { who: "Jarvis", text: "Two things, sir: the design review at 3:30 and a call with the placement cell at 5.", at: t },
    { who: "you", text: "Move the review to tomorrow morning and tell the team.", at: t },
    { who: "step", text: "updating the calendar", at: t },
    { who: "step", text: "sending a message to the team", at: t },
    { who: "Jarvis", text: "Done. The review is now tomorrow at 10, and the team has the new time.", at: t },
  ]);
  setJobs([
    { bot: "Jarvis", topic: "internship follow-ups", state: "needs_approval", seconds: 260 },
    { bot: "Coach", topic: "interview prep notes", state: "working", seconds: 45 },
  ]);
  setTeam(["Jarvis", "Coach"]);
  return () => {};
}
