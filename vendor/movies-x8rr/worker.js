// One-shot Bun worker. Scraper diagnostics go to stderr; stdout is JSON-only.
console.log = (...args) => console.error(...args);
console.info = (...args) => console.error(...args);
console.warn = (...args) => console.error(...args);

await import("./src/net.js");
const [{ PROVIDERS, scrapeAll }, { pstreamTasks }] = await Promise.all([
  import("./src/providers.js"),
  import("./src/pstream.js"),
]);

try {
  const input = JSON.parse(await Bun.stdin.text());
  const type = input.mediaType === "movie" ? "movie" : "tv";
  if (!input.tmdbId || (type === "tv" && (!input.season || !input.episode))) {
    throw new Error("Invalid movie/TV coordinates supplied to scraper worker.");
  }
  const tasks = [...PROVIDERS, ...pstreamTasks(type)];
  const streams = await scrapeAll(
    type, String(input.tmdbId),
    type === "tv" ? Number(input.season) : undefined,
    type === "tv" ? Number(input.episode) : undefined,
    tasks,
  );
  process.stdout.write(JSON.stringify({ streams }));
} catch (error) {
  console.error("[movies-x8rr-worker]", error?.stack || error);
  process.stdout.write(JSON.stringify({ streams: [], error: String(error?.message || error) }));
}
