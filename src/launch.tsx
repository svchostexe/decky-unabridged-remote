import { callable, toaster } from "@decky/api";
import { DialogButton, Focusable, ModalRoot, showModal } from "@decky/ui";
import { useState } from "react";
import { Cover } from "./cover";

type Book = { asin: string; title: string; author: string; percent: number; minutesLeft: number; started: boolean };
type Prompt = { enabled: boolean; ready: boolean; books: Book[] };

export const getPrompt = callable<[], Prompt>("get_prompt");
const saveAsk = callable<[enabled: boolean], boolean>("set_ask_on_launch");
const pauseBook = callable<[action: string], boolean>("control");
const playBook = callable<[asin: string], string>("play_book");

// Read ahead of time: a launch has to be held at once or the game is already starting.
let prompt: Prompt = { enabled: false, ready: false, books: [] };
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

const left = (minutes: number) =>
  minutes >= 60 ? `${Math.floor(minutes / 60)} hr ${minutes % 60} min` : `${minutes} min`;

function BookPrompt({ books, onDone, closeModal }: { books: Book[]; onDone: (started: boolean) => void; closeModal?: () => void }) {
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
  return (
    <ModalRoot onCancel={skip} closeModal={skip} bDisableBackgroundDismiss>
      <h2 style={{ margin: "0 0 12px" }}>Listen to a book while you play?</h2>
      <Focusable style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <DialogButton onClick={skip}>{starting ? "Start the game now" : "No book, just play"}</DialogButton>
        <Focusable style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: "50vh", overflowY: "auto" }}>
          {books.map((book) => (
            <DialogButton key={book.asin} style={{ textAlign: "left", display: "flex", alignItems: "center", gap: 12, padding: 8 }} onClick={() => choose(book)}>
              <Cover asin={book.asin} size={56} />
              <div style={{ minWidth: 0 }}>
              <div>{book.title}</div>
              <div style={{ fontSize: 12, opacity: 0.7 }}>
                {starting === book.asin
                  ? "Starting…"
                  : book.started
                    ? `${left(book.minutesLeft)} left · ${book.percent}% · ${book.author}`
                    : `Not started · ${left(book.minutesLeft)} · ${book.author}`}
              </div>
              </div>
            </DialogButton>
          ))}
        </Focusable>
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
  const steam = (window as any).SteamClient;
  // The launch we make ourselves after asking, which must not ask again.
  let passed = { id: "", until: 0 };
  let asking = false;
  // The game a book was picked for, until it closes.
  let bookFor: number | null = null;

  const isUnabridged = (id: string) =>
    /unabridged/i.test((window as any).appStore?.GetAppOverviewByGameID?.(id)?.display_name ?? "");

  const onStart = (actionId: number, id: string, action: string, source: number) => {
    if (action !== "LaunchApp" || asking || !prompt.ready || isUnabridged(id)) return;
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
      showModal(<BookPrompt books={prompt.books} onDone={launch} />);
    } catch (e) {
      console.error("Unabridged Remote: could not ask about a book", e);
      launch();
    }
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
    refresh();
  });
  refresh();
  const poll = window.setInterval(refresh, 30_000);
  return () => {
    start.unregister();
    life.unregister();
    window.clearInterval(poll);
  };
}
