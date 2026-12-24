"use client";

import { motion } from "framer-motion";

export default function Template({ children }: { children: React.ReactNode }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 15, filter: "blur(4px)" }}
      // Clear the filter and transform once the entrance ends: while either is
      // set, this div becomes the containing block for every position: fixed
      // child, and Settings (fixed inset-0) collapsed to this div's 0 px height.
      animate={{ opacity: 1, y: 0, filter: "blur(0px)", transitionEnd: { filter: "none", transform: "none" } }}
      transition={{
        ease: "easeInOut",
        duration: 0.6,
        type: "spring",
        stiffness: 260,
        damping: 20,
      }}
      className="w-full h-full flex-grow flex flex-col"
    >
      {children}
    </motion.div>
  );
}
