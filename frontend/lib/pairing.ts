// Pairing this browser with the core (audit 2026-12-24).
//
// The core used to trust any connection whose Origin header named this page, and any local program can write that
// header. It now wants its token on every websocket and every HTTP call (backend/syrax/auth.py), and it no longer
// serves the token to anyone. The launcher, which may read the token's file, opens this page as
// http://localhost:3000/#token=<token>: the part after `#` is never sent to a server. The page reads it once,
// keeps it in this browser's storage, and takes it out of the address bar so it is not left in the history, a
// bookmark or a screenshot. A browser that has no token, or whose token the core refuses, shows the pairing
// screen (components/Pairing.tsx) instead of the HUD.
//
// No imports: Node's type stripping runs this file in the tests.

/** Where the token is kept, next to the other `syrax.` settings of this browser. */
export const TOKEN_KEY = "syrax.token";
/** The header the core reads the token from on an HTTP request (auth.HEADER). */
export const TOKEN_HEADER = "X-SYRAX-Token";
/** The name of the token in the launcher's link: `#token=...`. */
export const FRAGMENT_KEY = "token";

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

// A browser may have no storage, or one that throws (private mode, a full or blocked store). The token is then kept
// for the life of the page, so the pairing still works until the tab is reloaded.
let inMemory: string | null = null;

function browserStore(): Store | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

/** A token as it may be sent: trimmed, no whitespace inside, not absurdly long; null for anything else. */
export function cleanToken(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const t = raw.trim();
  return t && t.length <= 512 && !/\s/.test(t) ? t : null;
}

/** What the human pasted: the token itself, or the whole link `python syrax.py --open` prints. */
export function tokenFromPaste(raw: string): string | null {
  const text = raw.trim();
  const at = text.indexOf("#"); // a token never holds one; a link holds the token after it
  return at >= 0 ? tokenFromFragment(text.slice(at)) : cleanToken(text);
}

/** The token in a URL fragment (`#token=...`), null when there is none. */
export function tokenFromFragment(hash: string): string | null {
  const body = hash.startsWith("#") ? hash.slice(1) : hash;
  if (!body) return null;
  try {
    return cleanToken(new URLSearchParams(body).get(FRAGMENT_KEY));
  } catch {
    return null;
  }
}

export function storedToken(store: Store | null = browserStore()): string | null {
  try {
    const kept = cleanToken(store?.getItem(TOKEN_KEY));
    if (kept) return kept;
  } catch {
    /* a storage that throws holds nothing */
  }
  return inMemory;
}

export function storeToken(token: string, store: Store | null = browserStore()): boolean {
  const t = cleanToken(token);
  if (!t) return false;
  inMemory = t;
  try {
    store?.setItem(TOKEN_KEY, t);
  } catch {
    /* kept for this page only */
  }
  return true;
}

export function forgetToken(store: Store | null = browserStore()): void {
  inMemory = null;
  try {
    store?.removeItem(TOKEN_KEY);
  } catch {
    /* nothing was kept there */
  }
}

interface Address {
  hash: string;
  pathname: string;
  search: string;
}

interface AddressBar {
  replaceState(data: unknown, unused: string, url?: string | URL | null): void;
}

/** Read the token from the address the page was opened with, keep it, and take it out of the address bar. Run once
 * at load. True when a token was taken. A fragment with other parts keeps them; one without a token is left alone. */
export function adoptFragment(
  address: Address | undefined = typeof location === "undefined" ? undefined : location,
  bar: AddressBar | undefined = typeof history === "undefined" ? undefined : history,
  store: Store | null = browserStore(),
): boolean {
  if (!address) return false;
  const body = address.hash.startsWith("#") ? address.hash.slice(1) : address.hash;
  if (!body) return false;
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(body);
  } catch {
    return false;
  }
  if (!params.has(FRAGMENT_KEY)) return false;
  const token = cleanToken(params.get(FRAGMENT_KEY));
  // removed from the address bar whether or not it was usable: what was in the link is not left on show
  params.delete(FRAGMENT_KEY);
  const rest = params.toString();
  try {
    bar?.replaceState(null, "", address.pathname + address.search + (rest ? `#${rest}` : ""));
  } catch {
    /* an address bar that cannot be rewritten: the token is still taken */
  }
  return token ? storeToken(token, store) : false;
}

// ——— HTTP ———

type Refused = () => void;
const refusedListeners = new Set<Refused>();

/** Told when the core answers 401 to a call that carried this browser's token (or none): the UI shows the pairing
 * screen. Returns the function that stops listening. */
export function onRefused(fn: Refused): () => void {
  refusedListeners.add(fn);
  return () => {
    refusedListeners.delete(fn);
  };
}

/** `fetch` to the core with the token on it. A 401 (no token, or one the core does not accept) is reported to the
 * listeners and returned as it is, so the caller's own error path still runs. 403 is a foreign Origin, not a token
 * problem, and a failed fetch is a core that is not running: neither says anything about the pairing. */
export async function apiFetch(
  url: string,
  init: RequestInit = {},
  token: string | null = storedToken(),
  send: typeof fetch = fetch,
): Promise<Response> {
  const headers = new Headers(init.headers);
  if (token) headers.set(TOKEN_HEADER, token);
  const res = await send(url, { ...init, headers });
  if (res.status === 401) for (const fn of [...refusedListeners]) fn();
  return res;
}
