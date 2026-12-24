import { NextResponse } from "next/server";
import { auth } from "@/auth";

// Routes that require a signed-in session. Everything else (marketing pages,
// /login, /signup) stays public.
const PROTECTED_PREFIXES = [
  "/today", "/reflect", "/commitments", "/people", "/privacy", "/decisions", "/wellbeing", "/projects", "/code",
  "/settings", "/garden", "/welcome", "/review",
  "/memory", "/flower", "/cli",
];

export default auth((req) => {
  const { pathname } = req.nextUrl;
  const isProtected = PROTECTED_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`)
  );

  if (isProtected && !req.auth) {
    const loginUrl = new URL("/login", req.nextUrl.origin);
    // Keep the query string: /cli carries the device code that the whole
    // sign-in flow is about, and dropping it strands the user on a blank form.
    loginUrl.searchParams.set("callbackUrl", pathname + req.nextUrl.search);
    return NextResponse.redirect(loginUrl);
  }

  return NextResponse.next();
});

export const config = {
  matcher: [
    // Skip Next.js internals and all static files, unless found in search params
    '/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)',
    // Always run for API routes
    '/(api|trpc)(.*)',
  ],
};
