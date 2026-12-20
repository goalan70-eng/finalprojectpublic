// Motion that answers a press. Where the browser has view transitions and the person has not asked for less
// motion, a change to the page is shown as a move between its two states; otherwise the same change is made at
// once, in the call itself. styles.css decides what moves: it names elements only while <html data-moving> is set.
// Nothing here waits on the network or keeps anything between visits.

export const canMove = () => Boolean(document.startViewTransition)
  && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;

let latest = 0;

// Makes `change` (a function that updates the page) as a move of the given kind: "panels" (the three panels
// take new places) or "open" (the pressed place travels to the opened original). Resolves once the page is
// updated, not when the move has finished playing; rejects if `change` throws.
export function moving(kind, change) {
  if (!canMove()) {
    change();
    return Promise.resolve();
  }
  const root = document.documentElement;
  const turn = ++latest;
  root.dataset.moving = kind;
  const transition = document.startViewTransition(change);
  // A newer move may have started by the time this one ends; the names stay for that one.
  const done = () => { if (turn === latest) delete root.dataset.moving; };
  transition.finished.then(done, done);
  transition.ready.catch(() => {}); // skipped (page hidden, or a newer move took over): the change is still made
  return transition.updateCallbackDone;
}
