// Lets `node --test extension/tests` (a folder, not a file pattern) run every test file here.
import { readdirSync } from "node:fs";

for (const name of readdirSync(new URL(".", import.meta.url)).sort()) {
  if (name.endsWith(".test.js")) await import(new URL(name, import.meta.url));
}
