/**
 * M7g-1 (founder brief item 1): Settings → You. The member's first name and how to say it, stored per workspace (not a
 * secret). Speech uses "Say it as"; text uses the spelling. Play says the greeting in the Advisor's voice.
 * Item 4: Settings → Look & voice lists each agent with its voice and a Play sample.
 */
import { Play, Square } from "lucide-react";
import { useEffect, useState } from "react";

import { ErrorNote, Section } from "@/components/common";
import { Face } from "@/components/boardroom/faces";
import { Button } from "@/components/ui/button";
import { fetchProfile, fetchVoices, playSample, putProfile, type AgentVoice } from "@/lib/api";
import { onPlaying, playingKey } from "@/lib/player";

/** F48: what the app's one player is playing or loading, so the button that plays shows Stop. */
function usePlayingKey(): string | null {
  const [key, setKey] = useState<string | null>(playingKey());
  useEffect(() => onPlaying(setKey), []);
  return key;
}

const fieldClass = "h-11 w-full rounded-lg border border-border-strong bg-background px-3 text-[14px]";

export function YouCard() {
  const [name, setName] = useState("");
  const [sayAs, setSayAs] = useState("");
  const [saved, setSaved] = useState<{ first_name: string; say_as: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");

  useEffect(() => {
    fetchProfile()
      .then((p) => {
        setName(p.first_name);
        setSayAs(p.say_as);
        setSaved({ first_name: p.first_name, say_as: p.say_as });
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Your name could not be read"));
  }, []);

  const dirty = saved !== null && (saved.first_name !== name.trim() || saved.say_as !== sayAs.trim());

  const save = async () => {
    setError(null);
    try {
      const p = await putProfile({ first_name: name.trim(), say_as: sayAs.trim() });
      setSaved({ first_name: p.first_name, say_as: p.say_as });
      setName(p.first_name);
      setSayAs(p.say_as);
      setNote("Saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Your name could not be saved");
    }
  };

  const play = async () => {
    setError(null);
    const spoken = sayAs.trim() || name.trim();
    try {
      await playSample("advisor", spoken ? `Hello, ${spoken}.` : "Hello.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "The voice could not play");
    }
  };

  return (
    <Section title="You">
      <div className="flex flex-col gap-3" data-testid="you-card">
        <p className="text-[13px] text-muted-foreground">How the Advisor greets you. The voice uses “Say it as”; the screen uses your spelling.</p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-[13px]">
            First name
            <input
              className={fieldClass}
              value={name}
              maxLength={40}
              autoComplete="given-name"
              onChange={(e) => {
                setName(e.target.value);
                setNote("");
              }}
              data-testid="you-name"
            />
          </label>
          <label className="flex flex-col gap-1 text-[13px]">
            Say it as (optional)
            <input
              className={fieldClass}
              value={sayAs}
              maxLength={40}
              placeholder={name ? `e.g. how “${name}” sounds` : "e.g. Shreedhar"}
              onChange={(e) => {
                setSayAs(e.target.value);
                setNote("");
              }}
              data-testid="you-say-as"
            />
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="outline" className="min-h-[44px] gap-1.5 rounded-full" onClick={() => void play()} data-testid="you-play">
            <Play aria-hidden="true" className="h-4 w-4" />
            Play
          </Button>
          <Button type="button" className="min-h-[44px] rounded-full" disabled={!dirty} onClick={() => void save()} data-testid="you-save">
            Save name
          </Button>
          {note ? (
            <span role="status" className="text-[13px] text-ok">
              {note}
            </span>
          ) : null}
        </div>
        {error ? <ErrorNote>{error}</ErrorNote> : null}
      </div>
    </Section>
  );
}

/** B4-fix1 F16: the quiet piano while the team works, on or off. Saying "No music" turns the same switch off. */
export function MusicSwitch() {
  const [on, setOn] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchProfile()
      .then((p) => setOn(p.music !== false))
      .catch(() => setError("The music setting could not be read"));
  }, []);

  const change = async (next: boolean) => {
    setError(null);
    setOn(next);
    try {
      setOn((await putProfile({ music: next })).music !== false);
    } catch (err) {
      setOn(!next);
      setError(err instanceof Error ? err.message : "The music setting could not be saved");
    }
  };

  return (
    <div className="flex flex-col gap-1" data-testid="music-setting">
      <label className="flex min-h-[44px] cursor-pointer items-center justify-between gap-3 text-[13px]">
        <span>Quiet piano while the team works: {on === null ? "…" : on ? "on" : "off"}</span>
        <input
          type="checkbox"
          data-testid="music-switch"
          checked={on === true}
          disabled={on === null}
          onChange={(e) => void change(e.target.checked)}
          className="h-5 w-5 accent-signal disabled:opacity-50"
        />
      </label>
      <p className="text-xs text-muted-foreground">
        It plays softly in the Boardroom when the team needs more than a few seconds, and stops when anyone speaks. You
        can also say “No music”.
      </p>
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

export function AgentVoices() {
  const playing = usePlayingKey();
  const [voices, setVoices] = useState<AgentVoice[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    fetchVoices()
      .then((v) => setVoices(v.voices.filter((x) => x.speaker !== "planner" && x.speaker !== "verifier")))
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "The voices could not be read"));
  }, []);
  const play = async (speaker: string) => {
    setError(null);
    try {
      await playSample(speaker);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The voice could not play");
    }
  };
  return (
    <div className="flex flex-col gap-2" data-testid="agent-voices">
      <p className="text-[13px]">Each advisor speaks in its own voice.</p>
      <ul className="grid grid-cols-1 gap-2 lg:grid-cols-2">
        {voices.map((v) => (
          <li key={v.speaker} className="flex items-center gap-3 rounded-lg border border-border bg-background p-2.5" data-testid="agent-voice">
            <Face type={v.speaker} size={32} />
            <div className="min-w-0 flex-1">
              <p className="truncate text-[13px] font-medium">{v.name}</p>
              <p className="truncate text-xs text-muted-foreground">{v.accent || v.voice}</p>
            </div>
            <Button type="button" variant="outline" size="sm" className="min-h-[44px] gap-1 rounded-full" aria-label={`Play ${v.name}'s voice`} onClick={() => void play(v.speaker)}>
              {playing === `sample:${v.speaker}:` ? <Square aria-hidden="true" className="h-3.5 w-3.5" /> : <Play aria-hidden="true" className="h-3.5 w-3.5" />}
              {playing === `sample:${v.speaker}:` ? "Stop" : "Play"}
            </Button>
          </li>
        ))}
      </ul>
      {error ? <ErrorNote>{error}</ErrorNote> : null}
    </div>
  );
}
