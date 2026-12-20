// start.html was the AI connection page; the connection is now chapter 06 of the book in index.html (2026-12-09).
// Old addresses still land there: start.html#connect opens AI settings, start.html opens the book.
// A classic script in <head>, so it runs before anything is drawn and also from disk, where modules are refused.
location.replace(location.hash === "#connect" ? "index.html#connect" : "index.html");
