import type { NextConfig } from "next";

// The demo page is plain files, without a server.
const demo: NextConfig =
  process.env.NEXT_PUBLIC_DEMO === "1"
    ? { output: "export", basePath: process.env.NEXT_PUBLIC_BASE_PATH }
    : {};

const nextConfig: NextConfig = {
  ...demo,
  devIndicators: false, // the badge would cover the file list
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
