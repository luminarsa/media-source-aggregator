// One-shot Bun worker. Scraper diagnostics go to stderr; stdout is JSON-only.
console.log = (...args) => console.error(...args);
console.info = (...args) => console.error(...args);
console.warn = (...args) => console.error(...args);

await import("./src/net.js");

try {
  const input = JSON.parse(await Bun.stdin.text());
  const type = input.mediaType === "movie" ? "movie" : "tv";
  if (!input.tmdbId || (type === "tv" && (!input.season || !input.episode))) {
    throw new Error("Invalid movie/TV coordinates supplied to scraper worker.");
  }

  // Load the custom x8rr providers independently of P-Stream. A failed or
  // unavailable P-Stream dependency must never prevent the custom providers
  // from running (the previous eager Promise.all import made that fatal).
  const { PROVIDERS, scrapeAll } = await import("./src/providers.js");
  let pstream = [];
  try {
    const mod = await import("./src/pstream.js");
    pstream = mod.pstreamTasks(type);
    console.error("[movies-x8rr] P-Stream tasks loaded:", pstream.length);
  } catch (error) {
    console.error("[movies-x8rr] P-Stream unavailable; continuing with custom providers:", error?.stack || error);
  }

  const tasks = [...PROVIDERS, ...pstream].map((provider) => ({
    ...provider,
    extract: async (...args) => {
      try {
        const streams = await provider.extract(...args);
        console.error("[movies-x8rr] provider settled:", provider.id, "streams:", Array.isArray(streams) ? streams.length : 0);
        return Array.isArray(streams) ? streams : [];
      } catch (error) {
        console.error("[movies-x8rr] provider failed:", provider.id, error?.stack || error);
        return [];
      }
    },
  }));

  console.error("[movies-x8rr] starting scrape:", {
    type, tmdbId: String(input.tmdbId), season: input.season,
    episode: input.episode, customProviders: PROVIDERS.length, pstreamProviders: pstream.length,
  });
  const streams = await scrapeAll(
    type, String(input.tmdbId),
    type === "tv" ? Number(input.season) : undefined,
    type === "tv" ? Number(input.episode) : undefined,
    tasks,
  );
  console.error("[movies-x8rr] scrape complete; validated streams:", streams.length);
  process.stdout.write(JSON.stringify({ streams }));
} catch (error) {
  console.error("[movies-x8rr-worker]", error?.stack || error);
  process.stdout.write(JSON.stringify({ streams: [], error: String(error?.message || error) }));
}
