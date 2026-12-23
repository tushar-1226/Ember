import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The garden and the lab moved into the Memory section; keep old links working.
  async redirects() {
    return [
      { source: "/garden", destination: "/memory", permanent: false },
      { source: "/lab", destination: "/memory/lab", permanent: false },
    ];
  },
};

export default nextConfig;
