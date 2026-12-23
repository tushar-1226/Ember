"use client";

import { useEffect, useState } from "react";
import { TimeTravel } from "@/components/time-travel";
import { getMemoryStats } from "@/lib/api";

export default function TimeTravelPage() {
  // The slider starts at the first thing Ember learned; wait for that date so
  // the range doesn't jump once it arrives.
  const [oldest, setOldest] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    getMemoryStats()
      .then((s) => setOldest(s.oldest_memory))
      .catch(() => setOldest(null));
  }, []);

  if (oldest === undefined) return <p className="font-mono text-[12px] text-faint">Loading</p>;
  return <TimeTravel oldest={oldest} />;
}
