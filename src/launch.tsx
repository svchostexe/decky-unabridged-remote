import { callable, toaster } from "@decky/api";
import { DialogButton, Focusable, ModalRoot, Router, showModal } from "@decky/ui";
import { useState } from "react";
import { Cover } from "./cover";

type Book = { asin: string; title: string; author: string; percent: number; minutesLeft: number; started: boolean };
type Prompt = { enabled: boolean; ready: boolean; books: Book[]; last: string; quiet: string[] };

export const getPrompt = callable<[], Prompt>("get_prompt");
const saveAskFor = callable<[game: string, ask: boolean], boolean>("set_ask_for_game");
const setGame = callable<[game: string], boolean>("set_game");
const saveAsk = callable<[enabled: boolean], boolean>("set_ask_on_launch");
const pauseBook = callable<[action: string], boolean>("control");
const playBook = callable<[asin: string], string>("play_book");

// Read ahead of time: a launch has to be held at once or the game is already starting.
let prompt: Prompt = { enabled: false, ready: false, books: [], last: "", quiet: [] };
const refresh = async () => {
  try {
    prompt = await getPrompt();
  } catch {
    prompt = { ...prompt, ready: false };
  }
};

export const setAskOnLaunch = async (on: boolean) => {
  const ok = await saveAsk(on);
  await refresh();
  return ok;
};

export const setAskForGame = async (game: string, ask: boolean) => {
  const ok = await saveAskFor(game, ask);
  await refresh();
  return ok;
};

/** The game on screen, if any. Unabridged itself doesn't count. */
export const currentGame = () => {
  const app = Router.MainRunningApp;
  return app && !/unabridged/i.test(app.display_name) ? { id: String(app.appid), name: app.display_name } : null;
};

const left = (minutes: number) =>
  minutes >= 60 ? `${Math.floor(minutes / 60)} hr ${minutes % 60} min` : `${minutes} min`;

function BookPrompt({ books, last, game, onNever, onDone, closeModal }: { books: Book[]; last: string; game: string; onNever: () => void; onDone: (started: boolean) => void; closeModal?: () => void }) {
  const [starting, setStarting] = useState("");
  const finish = (started = false) => {
    closeModal?.();
    onDone(started);
  };
  const skip = () => finish();
  const choose = async (book: Book) => {
    if (starting) return;
    setStarting(book.asin);
    let problem: string;
    try {
      problem = await playBook(book.asin);
    } catch (e) {
      problem = String(e);
    }
    if (problem) toaster.toast({ title: "Book not started", body: problem });
    finish(!problem);
  };
  const row = (book: Book, resume = false) => (
    <DialogButton key={book.asin} style={{ textAlign: "left", display: "flex", alignItems: "center", gap: 12, padding: 8 }} onClick={() => choose(book)}>
      <Cover asin={book.asin} size={56} />
      <div style={{ minWidth: 0 }}>
        <div>{resume ? `Continue ${book.title}` : book.title}</div>
        <div style={{ fontSize: 12, opacity: 0.7 }}>
          {starting === book.asin
            ? "Starting…"
            : book.started
              ? `${left(book.minutesLeft)} left · ${book.percent}% · ${book.author}`
              : `Not started · ${left(book.minutesLeft)} · ${book.author}`}
        </div>
      </div>
    </DialogButton>
  );
  const recent = books.find((book) => book.asin === last);
  return (
    <ModalRoot onCancel={skip} closeModal={skip} bDisableBackgroundDismiss>
      <h2 style={{ margin: "0 0 12px" }}>Listen to a book while you play?</h2>
      <Focusable style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        {recent && row(recent, true)}
        <DialogButton onClick={skip}>{starting ? "Start the game now" : "No book, just play"}</DialogButton>
        <Focusable style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: "50vh", overflowY: "auto" }}>
          {books.filter((book) => book !== recent).map((book) => row(book))}
        </Focusable>
        {!starting && (
          <DialogButton onClick={() => { closeModal?.(); onNever(); }}>Don't ask for {game || "this game"}</DialogButton>
        )}
      </Focusable>
    </ModalRoot>
  );
}

// A non-Steam game's 64-bit id carries its app id in the top half.
const appIdOf = (gameId: string) => {
  const id = BigInt(gameId);
  return Number(id > 0xffffffffn ? id >> 32n : id);
};

/** Holds a game launch, asks about a book, then launches the game. A book picked
 *  there pauses when that game closes. Returns the cleanup. */
export function installLaunchPrompt() {
  let launched = "";
  const steam = (window as any).SteamClient;
  // The launch we make ourselves after asking, which must not ask again.
  let passed = { id: "", until: 0 };
  let asking = false;
  // The game a book was picked for, until it closes.
  let bookFor: number | null = null;

  // Takes a game id or an app id.
  const nameOf = (id: string): string => {
    const store = (window as any).appStore;
    return (store?.GetAppOverviewByGameID?.(id) ?? store?.GetAppOverviewByAppID?.(Number(id)))?.display_name ?? "";
  };
  const isUnabridged = (id: string) =>
    /unabridged/i.test(nameOf(id));

  const onStart = (actionId: number, id: string, action: string, source: number) => {
    if (action !== "LaunchApp" || isUnabridged(id)) return;
    const game = String(appIdOf(id));
    launched = game;
    if (asking || !prompt.ready || prompt.quiet.includes(game)) return;
    if (passed.id === id && Date.now() < passed.until) return;
    steam.Apps.CancelGameAction(actionId);
    asking = true;
    let done = false;
    const launch = (started = false) => {
      if (done) return;
      done = true;
      asking = false;
      bookFor = started ? appIdOf(id) : null;
      passed = { id, until: Date.now() + 60_000 };
      steam.Apps.RunGame(id, "", -1, source);
    };
    try {
      showModal(
        <BookPrompt
          books={prompt.books} last={prompt.last} game={nameOf(id)} onDone={launch}
          onNever={() => {
            setAskForGame(game, false).catch((e) => console.error("Unabridged Remote: could not save", e));
            launch();
          }}
        />,
      );
    } catch (e) {
      console.error("Unabridged Remote: could not ask about a book", e);
      launch();
    }
  };

  const tellGame = (game: string) => {
    if (isUnabridged(game)) return;
    setGame(game).catch((e) => console.error("Unabridged Remote: could not note the game", e));
  };

  const start = steam.Apps.RegisterForGameActionStart(onStart);
  const life = steam.GameSessions.RegisterForAppLifetimeNotifications(async (n: { unAppID: number; bRunning: boolean }) => {
    // A game that has closed may be launched again, and asked about again.
    if (!n.bRunning) passed = { id: "", until: 0 };
    // Steam can report 0 for a non-Steam game.
    if (!n.bRunning && bookFor !== null && (n.unAppID === bookFor || n.unAppID === 0)) {
      bookFor = null;
      await pauseBook("pause").catch((e) => console.error("Unabridged Remote: could not pause", e));
    }
    // Steam may not name the running game yet, so go by what was launched.
    if (n.bRunning) tellGame(n.unAppID ? String(n.unAppID) : launched);
    else tellGame(currentGame()?.id ?? "");
    refresh();
  });
  const check = () => {
    refresh();
    // Also covers the plugin being reloaded during a game.
    tellGame(currentGame()?.id ?? "");
  };
  check();
  const poll = window.setInterval(check, 30_000);
  return () => {
    start.unregister();
    life.unregister();
    window.clearInterval(poll);
  };
}
