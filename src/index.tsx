import { callable, definePlugin } from "@decky/api";
import {
  ButtonItem, DialogButton, Dropdown, Field, Focusable, PanelSection, PanelSectionRow, SliderField, staticClasses, ToggleField,
} from "@decky/ui";
import { useEffect, useRef, useState } from "react";
import { currentGame, installLaunchPrompt, setAskForGame, setAskOnLaunch, getPrompt } from "./launch";
import { Cover } from "./cover";
import { FaBookOpen, FaPause, FaPlay, FaRedo, FaStepBackward, FaStepForward, FaUndo } from "react-icons/fa";

type Side = "both" | "left" | "right";

type State = {
  available: boolean;
  timer: number;
  playing?: boolean;
  chapter?: string;
  book?: string;
  author?: string;
  length?: number;
  position?: number;
  track?: string;
  asin?: string;
  volume?: number | null;
  gameVolume?: number | null;
  side?: Side;
  problem?: string;
};

const getState = callable<[], State>("get_state");
const control = callable<[action: string], boolean>("control");
const skip = callable<[seconds: number], boolean>("skip");
const chapter = callable<[which: "restart" | "next"], boolean>("chapter");
const seekTo = callable<[track: string, seconds: number], boolean>("seek_to");
const setVolume = callable<[percent: number, kind: "book" | "game"], boolean>("set_volume");
const setSide = callable<[side: Side], boolean>("set_side");
const setUp = callable<[], boolean>("set_up");
const setTimer = callable<[minutes: number], number>("set_timer");

const TIMERS = [0, 15, 30, 45, 60, 90].map((m) => ({ data: m, label: m ? `${m} minutes` : "Off" }));

const SIDES: { data: Side; label: string }[] = [
  { data: "both", label: "Both" },
  { data: "left", label: "Left only" },
  { data: "right", label: "Right only" },
];

const clock = (total: number) => {
  const s = Math.max(0, Math.floor(total));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const pad = (n: number) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
};

function Content() {
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState("");
  const [fixing, setFixing] = useState(false);
  const [ask, setAsk] = useState(true);
  const [quiet, setQuiet] = useState<string[]>([]);
  // A slider being dragged keeps its own value until the change is sent.
  const [draft, setDraft] = useState<{ position?: number; volume?: number; gameVolume?: number }>({});
  const pending = useRef<Record<string, number>>({});
  const alive = useRef(true);

  const refresh = async () => {
    try {
      const next = await getState();
      if (alive.current) setState(next);
    } catch (e) {
      if (alive.current) setError(String(e));
    }
  };

  useEffect(() => {
    alive.current = true;
    refresh();
    getPrompt().then((p) => { if (alive.current) { setAsk(p.enabled); setQuiet(p.quiet); } }).catch(() => {});
    const poll = window.setInterval(refresh, 2000);
    return () => {
      alive.current = false;
      window.clearInterval(poll);
    };
  }, []);

  const act = async (what: Promise<unknown>) => {
    try {
      const ok = await what;
      if (alive.current) setError(ok === false ? "Unabridged didn't respond." : "");
    } catch (e) {
      if (alive.current) setError(String(e));
    }
    await refresh();
  };

  const slide = (key: "position" | "volume" | "gameVolume", value: number, send: () => Promise<unknown>) => {
    setDraft((d) => ({ ...d, [key]: value }));
    window.clearTimeout(pending.current[key]);
    pending.current[key] = window.setTimeout(async () => {
      await act(send());
      if (alive.current) setDraft((d) => ({ ...d, [key]: undefined }));
    }, 350);
  };

  if (!state) return <PanelSection title={error || "Loading…"} />;

  const timer = (
    <PanelSectionRow>
      <Field label="Sleep timer" childrenLayout="below">
        <Dropdown
          rgOptions={TIMERS}
          selectedOption={state.timer ? undefined : 0}
          strDefaultLabel={state.timer ? `Pauses in ${clock(state.timer)}` : "Off"}
          onChange={(o) => act(setTimer(o.data))}
        />
      </Field>
    </PanelSectionRow>
  );

  // Shown without a book too, so a game turned down for one can go back up.
  const gameVolume = state.gameVolume != null && (
    <PanelSectionRow>
      <SliderField
        label="Game volume" value={draft.gameVolume ?? state.gameVolume} min={0} max={100} step={5} showValue
        onChange={(v) => slide("gameVolume", v, () => setVolume(v, "game"))}
      />
    </PanelSectionRow>
  );

  const speakers = (
    <PanelSectionRow>
      <Field label="Book speakers" description="Headphones always get both sides." childrenLayout="below">
        <Dropdown
          rgOptions={SIDES}
          selectedOption={state.side ?? "both"}
          onChange={(o) => act(setSide(o.data))}
        />
      </Field>
    </PanelSectionRow>
  );

  const problem = state.problem && (
    <PanelSectionRow>
      <ButtonItem
        layout="below" label={state.problem} description="Books can't play without it. This needs the internet."
        disabled={fixing}
        onClick={async () => {
          setFixing(true);
          try {
            await setUp();
          } catch (e) {
            if (alive.current) setError(String(e));
          }
          await refresh();
          if (alive.current) setFixing(false);
        }}
      >
        {fixing ? "Working…" : "Try again"}
      </ButtonItem>
    </PanelSectionRow>
  );

  const game = currentGame();
  const askToggle = (
    <>
    <PanelSectionRow>
      <ToggleField
        label="Ask when a game starts" checked={ask}
        onChange={(on) => { setAsk(on); act(setAskOnLaunch(on)); }}
      />
    </PanelSectionRow>
    {game && ask && (
      <PanelSectionRow>
        <ToggleField
          label={`Ask for ${game.name}`} checked={!quiet.includes(game.id)}
          onChange={(on) => {
            setQuiet((q) => (on ? q.filter((id) => id !== game.id) : [...q, game.id]));
            act(setAskForGame(game.id, on));
          }}
        />
      </PanelSectionRow>
    )}
    </>
  );

  if (!state.available)
    return (
      <PanelSection title="No book playing">
        {problem}
        <PanelSectionRow>Open Unabridged from your library and start a book, then launch your game.</PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={refresh}>Check again</ButtonItem>
        </PanelSectionRow>
        {gameVolume}
        {speakers}
        {state.timer > 0 && timer}
        {askToggle}
      </PanelSection>
    );

  const length = Math.floor(state.length ?? 0);
  const position = Math.min(draft.position ?? Math.floor(state.position ?? 0), length);
  const button = { minWidth: 0, flex: 1, padding: "10px 0" };

  return (
    <PanelSection title={state.book || "Unabridged"}>
      {problem}
      <PanelSectionRow>
        <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "8px 0" }}>
          <Cover asin={state.asin ?? ""} size={72} />
          <div style={{ minWidth: 0 }}>
            <div>{state.chapter}</div>
            <div style={{ fontSize: 12, opacity: 0.7 }}>{state.author}</div>
          </div>
        </div>
      </PanelSectionRow>
      <PanelSectionRow>
        <Focusable style={{ display: "flex", gap: 8 }} flow-children="horizontal">
          <DialogButton style={button} onClick={() => act(skip(-30))}><FaUndo /> 30</DialogButton>
          <DialogButton style={button} onClick={() => act(control("toggle"))}>
            {state.playing ? <FaPause /> : <FaPlay />}
          </DialogButton>
          <DialogButton style={button} onClick={() => act(skip(30))}>30 <FaRedo /></DialogButton>
        </Focusable>
      </PanelSectionRow>
      {length > 0 && (
        <PanelSectionRow>
          <Focusable style={{ display: "flex", gap: 8 }} flow-children="horizontal">
            <DialogButton style={button} onClick={() => act(chapter("restart"))}><FaStepBackward /> Restart</DialogButton>
            <DialogButton style={button} onClick={() => act(chapter("next"))}>Next <FaStepForward /></DialogButton>
          </Focusable>
        </PanelSectionRow>
      )}
      {length > 0 && (
        <PanelSectionRow>
          <SliderField
            label="Chapter" description={`${clock(position)} / ${clock(length)}`}
            value={position} min={0} max={length} step={15}
            onChange={(v) => slide("position", v, () => seekTo(state.track ?? "", v))}
          />
        </PanelSectionRow>
      )}
      {state.volume != null && (
        <PanelSectionRow>
          <SliderField
            label="Book volume" value={draft.volume ?? state.volume} min={0} max={100} step={5} showValue
            onChange={(v) => slide("volume", v, () => setVolume(v, "book"))}
          />
        </PanelSectionRow>
      )}
      {gameVolume}
      {speakers}
      {timer}
      {askToggle}
      {error && <PanelSectionRow>{error}</PanelSectionRow>}
    </PanelSection>
  );
}

export default definePlugin(() => ({
  onDismount: installLaunchPrompt(),
  name: "Unabridged Remote",
  titleView: <div className={staticClasses.Title}>Unabridged Remote</div>,
  content: <Content />,
  icon: <FaBookOpen />,
}));
