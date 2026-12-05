import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { toast } from "sonner";
import { account, cartApi } from "./api/endpoints";
import { onUnauthorized, refreshSession, setCsrfToken } from "./api/client";
import { DATA_MODE } from "./api/env";
import { errorText, isApiError, type ApiError } from "./api/errors";
import type { ApiUser } from "./api/types";
import { clearGuestToken, readGuestToken } from "./guest";

export type AuthStatus = "loading" | "authenticated" | "anonymous" | "error";
export interface RegisterInput {
  email?: string;
  phone?: string;
  password: string;
  first_name: string;
  last_name: string;
}

interface AuthCtx {
  status: AuthStatus;
  user: ApiUser | null;
  /** Failure of the initial /me probe that was NOT a plain 401 (offline, 5xx...). */
  error: ApiError | null;
  configured: boolean;
  login: (identifier: string, password: string) => Promise<void>;
  register: (b: RegisterInput) => Promise<void>;
  logout: () => Promise<void>;
  retry: () => void;
  updateUser: (u: ApiUser) => void;
}
const Ctx = createContext<AuthCtx | null>(null);

const KEEP_ALIVE_MS = 12 * 60 * 60 * 1000; // docs/api/ACCOUNTS_API.md: refresh on start and ~every 12 h
export const ME_KEY = ["me"] as const;

/** Everything that depends on who is signed in. Cleared on login/logout/session loss so no stale private data survives. */
const userScopedKeys = [
  ["cart"],
  ["wishlist"],
  ["orders"],
  ["order"],
  ["addresses"],
  ["checkout"],
  ["assistant"],
] as const;

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const live = DATA_MODE === "live";
  const [demoOut, setDemoOut] = useState(false);

  const me = useQuery({
    queryKey: ME_KEY,
    enabled: live,
    retry: false,
    staleTime: 5 * 60_000,
    queryFn: async ({ signal }) => {
      try {
        return await account.me({ signal });
      } catch (e) {
        if (isApiError(e) && e.kind === "unauthorized") return null;
        throw e;
      }
    },
  });

  const resetPrivate = useCallback(() => {
    for (const k of userScopedKeys) qc.removeQueries({ queryKey: k });
  }, [qc]);

  // The server ended the session (expired / revoked / password changed elsewhere): behave as signed out, say so once.
  const announced = useRef(false);
  useEffect(
    () =>
      onUnauthorized((e) => {
        if (qc.getQueryData(ME_KEY) == null) return;
        qc.setQueryData(ME_KEY, null);
        setCsrfToken(null);
        resetPrivate();
        if (!announced.current) {
          announced.current = true;
          toast.error(
            e.code === "session_expired"
              ? "نشست شما به پایان رسید، دوباره وارد شوید."
              : "برای ادامه وارد حساب کاربری شوید.",
          );
          setTimeout(() => {
            announced.current = false;
          }, 5000);
        }
      }),
    [qc, resetPrivate],
  );

  const user = live ? (me.data ?? null) : null;
  useEffect(() => {
    if (!user) return;
    const tick = () => {
      void refreshSession().catch(() => {
        /* a 401 is handled by onUnauthorized; network blips retry next tick */
      });
    };
    tick();
    const t = setInterval(tick, KEEP_ALIVE_MS);
    return () => clearInterval(t);
  }, [user?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const afterSignIn = useCallback(
    async (u: ApiUser) => {
      qc.setQueryData(ME_KEY, u);
      const guest = readGuestToken();
      if (guest) {
        // synchronize: fold the guest cart into the account cart, then forget the guest token
        try {
          await cartApi.merge(guest);
        } catch {
          /* an expired guest cart is simply dropped */
        }
        clearGuestToken();
      }
      resetPrivate();
    },
    [qc, resetPrivate],
  );

  const value = useMemo<AuthCtx>(() => {
    if (!live) {
      const demoUser =
        DATA_MODE === "demo" && !demoOut
          ? ({
              id: "demo",
              email: "sara@example.com",
              phone: "+989120000000",
              first_name: "سارا",
              last_name: "محمدی",
              full_name: "سارا محمدی",
              status: "active",
              email_verified: false,
              phone_verified: false,
              profile: { avatar_url: null, birth_date: null, language: "fa", currency: "IRT" },
            } as ApiUser)
          : null;
      return {
        status: demoUser ? "authenticated" : "anonymous",
        user: demoUser,
        error: null,
        configured: DATA_MODE === "demo",
        login: async () => {
          setDemoOut(false);
        },
        register: async () => {
          setDemoOut(false);
        },
        logout: async () => {
          setDemoOut(true);
        },
        retry: () => {},
        updateUser: () => {},
      };
    }
    const status: AuthStatus = me.isPending
      ? "loading"
      : me.isError
        ? "error"
        : me.data
          ? "authenticated"
          : "anonymous";
    return {
      status,
      user,
      configured: true,
      error: me.isError && isApiError(me.error) ? me.error : null,
      login: async (identifier, password) => {
        const r = await account.login(identifier, password);
        await afterSignIn(r.user);
      },
      register: async (b) => {
        const r = await account.register({ ...b });
        await afterSignIn(r.user);
      },
      logout: async () => {
        try {
          await account.logout();
        } catch (e) {
          if (!(isApiError(e) && e.kind === "unauthorized")) {
            toast.error(errorText(e));
            return;
          }
        }
        qc.setQueryData(ME_KEY, null);
        setCsrfToken(null);
        resetPrivate();
      },
      retry: () => {
        void me.refetch();
      },
      updateUser: (u) => qc.setQueryData(ME_KEY, u),
    };
  }, [
    live,
    demoOut,
    me.isPending,
    me.isError,
    me.data,
    me.error,
    user,
    afterSignIn,
    qc,
    resetPrivate,
  ]); // eslint-disable-line react-hooks/exhaustive-deps

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth() {
  const c = useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}
