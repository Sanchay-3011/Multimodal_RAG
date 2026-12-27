import type { NextConfig } from "next";

const nextConfig: NextConfig = {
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
