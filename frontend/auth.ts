import NextAuth, { CredentialsSignin } from "next-auth";
import type { Provider } from "next-auth/providers";
import Credentials from "next-auth/providers/credentials";
import Google from "next-auth/providers/google";
import { SignJWT } from "jose";

const apiBase = () => process.env.NEXT_PUBLIC_API_URL || "http://localhost:8080";

function authSecret(): Uint8Array {
  // Must match the backend's AUTH_SECRET exactly. No fallback: if it's unset,
  // fail loudly instead of signing tokens with something guessable.
  if (!process.env.AUTH_SECRET) {
    throw new Error("AUTH_SECRET is not set — cannot mint a backend session token.");
  }
  return new TextEncoder().encode(process.env.AUTH_SECRET);
}

/** Too many wrong passwords for this email; the login page shows why. */
class RateLimited extends CredentialsSignin {
  code = "rate_limited";
}

/** The backend didn't answer, so the password was never checked. */
class Unreachable extends CredentialsSignin {
  code = "unreachable";
}

const providers: Provider[] = [
  Credentials({
    name: "Credentials",
    credentials: {
      email: { label: "Email", type: "text" },
      password: { label: "Password", type: "password" },
    },
    async authorize(credentials) {
      if (!credentials?.email || !credentials?.password) return null;
      let res: Response;
      try {
        res = await fetch(`${apiBase()}/auth/login`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: credentials.email, password: credentials.password }),
        });
      } catch (err) {
        console.warn("Backend login request failed:", err);
        throw new Unreachable();
      }
      if (res.status === 429) throw new RateLimited();
      if (res.status >= 500) throw new Unreachable();
      if (!res.ok) return null;
      const user = await res.json();
      return { id: user.id, email: user.email };
    },
  }),
];

// Google sign-in exists only once its OAuth client is configured
// (AUTH_GOOGLE_ID and AUTH_GOOGLE_SECRET), so the login page can tell.
if (process.env.AUTH_GOOGLE_ID && process.env.AUTH_GOOGLE_SECRET) {
  providers.push(Google);
}

/**
 * Turn a finished Google sign-in into an Ember account id. The backend can't
 * see the OAuth exchange, so this server vouches for its result with a
 * two-minute token signed with AUTH_SECRET; its `typ` keeps it from ever
 * working as a session.
 */
async function emberIdForGoogle(profile: { sub?: string | null; email?: string | null; email_verified?: boolean | null }) {
  const assertion = await new SignJWT({
    email: profile.email,
    email_verified: profile.email_verified === true,
    typ: "oauth_google",
  })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(String(profile.sub))
    .setIssuedAt()
    .setExpirationTime("2m")
    .sign(authSecret());
  const res = await fetch(`${apiBase()}/auth/oauth/google`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ assertion }),
  });
  if (!res.ok) throw new Error(`Backend refused the Google sign-in (${res.status}).`);
  const user = await res.json();
  return { id: user.id as string, email: user.email as string };
}

export const { handlers, auth, signIn, signOut } = NextAuth({
  providers,
  session: { strategy: "jwt" },
  callbacks: {
    async signIn({ account, profile }) {
      // Only an address Google has confirmed may join or create an account.
      if (account?.provider === "google") return profile?.email_verified === true;
      return true;
    },
    async jwt({ token, user, account, profile }) {
      if (user) {
        let id = user.id as string;
        if (account?.provider === "google" && profile) {
          const ember = await emberIdForGoogle(profile);
          id = ember.id;
          token.email = ember.email;
        }
        token.id = id;
        // Mint a standard HS256 JWT for the backend.
        token.backendToken = await new SignJWT({ sub: id })
          .setProtectedHeader({ alg: "HS256" })
          .setIssuedAt()
          .setExpirationTime("30d")
          .sign(authSecret());
      }
      return token;
    },
    async session({ session, token }) {
      if (session.user) {
        session.user.id = token.id as string;
      }
      // Pass the backend token to the client session
      (session as any).backendToken = token.backendToken;
      return session;
    },
  },
  pages: {
    signIn: "/login",
    error: "/login",
  },
});
