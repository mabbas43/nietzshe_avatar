import type { NextConfig } from "next";

// Static export (out/): the site is one page with no server code, so it can be hosted free on a
// CDN that never sleeps.
const nextConfig: NextConfig = { output: "export" };

export default nextConfig;
