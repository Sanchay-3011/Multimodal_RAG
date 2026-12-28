// Build the demo page into out/. Usage: npm run build:demo [-- /base-path]
import { spawnSync } from "node:child_process";
import { cpSync, rmSync } from "node:fs";

cpSync("demo", "public/demo", { recursive: true });
try {
  const { status } = spawnSync(process.execPath, ["node_modules/next/dist/bin/next", "build"], {
    stdio: "inherit",
    env: { ...process.env, NEXT_PUBLIC_DEMO: "1", NEXT_PUBLIC_BASE_PATH: process.argv[2] ?? "" },
  });
  process.exitCode = status ?? 1;
} finally {
  rmSync("public/demo", { recursive: true, force: true }); // the real app must not ship it
}
