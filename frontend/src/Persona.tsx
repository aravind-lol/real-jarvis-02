import { useEffect, useRef, useState } from "react";
import { api, type Settings } from "./api";

// How Jarvis comes across and how a call is set up. Every control writes straight to the settings (PATCH /api/settings)
// and the next call, and the next request to MausBot, uses it. The lines under each personality are what it said
// greeting a real call.

interface Preset { id: string; label: string; blurb: string; voice: string; address: string }

const SOUNDS: Record<string, string> = {
  butler: "Good day, sir. I am at your service.",
  friend: "Hey there, good to hear from you. What's up today?",
  chief: "Hello. Ready for your instructions.",
  spark: "Hello boss, I'm online and ready to help you tackle the day!",
};
const LENGTHS: [string, string][] = [["short", "Short"], ["normal", "Conversational"], ["detailed", "Fuller"]];
const FALLBACK: Preset[] = [
  { id: "butler", label: "The Butler", blurb: "Calm, witty and British. Dry humour, crisp sentences, impeccable manners.", voice: "Charon", address: "sir" },
  { id: "friend", label: "The Friend", blurb: "Warm, relaxed and chatty, like a close friend who is glad you called.", voice: "Puck", address: "" },
  { id: "chief", label: "The Chief of Staff", blurb: "Brisk and precise. Leads with the answer, no small talk.", voice: "Orus", address: "" },
  { id: "spark", label: "The Spark", blurb: "Upbeat and playful, quick with a joke, never at the cost of a clear answer.", voice: "Zephyr", address: "" },
];
const FALLBACK_VOICES = ["Charon", "Puck", "Kore", "Aoede", "Fenrir", "Leda", "Orus", "Zephyr"];

export default function PersonaPanel({ settings, update }: { settings: Settings; update: (c: Settings) => Promise<void> | void }) {
  const [presets, setPresets] = useState<Preset[]>(FALLBACK);
  const [voices, setVoices] = useState<string[]>(FALLBACK_VOICES);
  const [saved, setSaved] = useState(false);
  const [notes, setNotes] = useState<string>(settings.persona_notes ?? "");
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    api("/persona").then((c) => { setPresets(c.personas); setVoices(c.voices); }).catch(() => {});
  }, []);
  useEffect(() => setNotes(settings.persona_notes ?? ""), [settings.persona_notes]);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const save = async (changes: Settings) => {
    await update(changes);
    setSaved(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setSaved(false), 1800);
  };
  const current = presets.find((p) => p.id === settings.persona) ?? presets[0];

  return (
    <main className="pz">
      <section className="card pz-main">
        <div className="card-head">
          <h2>Personality</h2>
          <span className={`pz-saved ${saved ? "show" : ""}`} role="status">{saved ? "Saved: used from the next call" : ""}</span>
        </div>
        <div className="pz-cards" role="radiogroup" aria-label="Personality">
          {presets.map((p) => {
            const on = p.id === settings.persona;
            return (
              <button key={p.id} role="radio" aria-checked={on} className={`pz-card ${on ? "on" : ""}`}
                      onClick={() => !on && save({ persona: p.id, live_voice: p.voice })}>
                <span className="pz-name">{p.label}<i aria-hidden>{on ? "✓" : ""}</i></span>
                <span className="pz-blurb">{p.blurb}</span>
                <span className="pz-sound">“{SOUNDS[p.id] ?? ""}”</span>
                <span className="pz-meta">{p.voice} voice{p.address ? ` · says “${p.address}”` : ""}</span>
              </button>
            );
          })}
        </div>
        <label className="row pz-notes">Your own notes on how it should talk
          <textarea value={notes} maxLength={400} rows={3} placeholder="For example: keep it light before 9am, and never explain things I already know."
                    onChange={(e) => setNotes(e.target.value)}
                    onBlur={() => notes.trim() !== (settings.persona_notes ?? "") && save({ persona_notes: notes.trim() })} />
          <span className="pz-count">{notes.length} / 400</span>
        </label>
      </section>

      <section className="card pz-side">
        <h2>On a call</h2>
        <label className="row">Voice
          <select value={settings.live_voice} onChange={(e) => save({ live_voice: e.target.value })}>
            {voices.map((v) => <option key={v} value={v}>{v}{v === current.voice ? " (suits this personality)" : ""}</option>)}
          </select>
        </label>
        <div className="row">How much it says at once
          <div className="pz-seg" role="radiogroup" aria-label="Reply length">
            {LENGTHS.map(([id, label]) => (
              <button key={id} role="radio" aria-checked={settings.reply_length === id} className={settings.reply_length === id ? "on" : ""}
                      onClick={() => settings.reply_length !== id && save({ reply_length: id })}>{label}</button>
            ))}
          </div>
        </div>
        <label className="row">What it calls you
          <input defaultValue={settings.address_as ?? ""} maxLength={24} placeholder={current.address ? `${current.address} (this personality's own)` : "Nothing, unless you set one"}
                 onBlur={(e) => e.target.value.trim() !== (settings.address_as ?? "") && save({ address_as: e.target.value.trim() })} />
        </label>
        <label className="row toggle"><input type="checkbox" checked={settings.english_only !== false} onChange={(e) => save({ english_only: e.target.checked })} />
          English only, whatever it thinks it heard</label>
        <label className="row">Hang up after
          <span className="pz-inline"><input type="number" min={1} max={60} defaultValue={settings.call_idle_minutes ?? 5}
                 onBlur={(e) => { const n = Math.min(60, Math.max(1, Number(e.target.value) || 5)); if (n !== settings.call_idle_minutes) save({ call_idle_minutes: n }); }} /> quiet minutes</span>
        </label>
        <label className="row">Calls run
          <select value={settings.live_via} onChange={(e) => save({ live_via: e.target.value })}>
            <option value="spidey">In Spidey: its own voice, no window</option>
            <option value="mausbot">In MausBot's window: its approvals and call record</option>
          </select>
        </label>
        <label className="row toggle"><input type="checkbox" checked={settings.call_keys !== false} onChange={(e) => save({ call_keys: e.target.checked })} />
          Hold Ctrl + Q to talk, Ctrl then Windows to mute</label>
        <p className="hint">Language and key changes apply when Spidey restarts; the rest from the next call.</p>
      </section>
    </main>
  );
}
