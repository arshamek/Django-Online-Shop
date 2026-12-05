/**
 * Guest-cart capability token. The server issues it once (POST /cart) and stores only its hash; whoever holds it
 * can read/modify that anonymous cart, so it lives in localStorage like the old local cart did, is sent only as the
 * X-Guest-Token header and is dropped as soon as the cart is merged into an account.
 */
const KEY = "maral-guest-cart";
export const readGuestToken = (): string | null => {
  try {
    return typeof localStorage === "undefined" ? null : localStorage.getItem(KEY);
  } catch {
    return null;
  }
};
export const saveGuestToken = (t: string) => {
  try {
    localStorage.setItem(KEY, t);
  } catch {
    /* private mode: cart lasts for this page only */
  }
};
export const clearGuestToken = () => {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
};
