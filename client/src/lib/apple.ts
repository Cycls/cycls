// The plans the iOS app sells, named as it names them (mobile-app src/billing/iap.ts)
const PLANS: Record<string, string> = { "com.cycls.app.pro.month": "Pro", "com.cycls.app.max.month": "Max" };

// An Apple purchase as the iOS app saves it to the profile (unsafe_metadata.apple): Apple's signed JWS. Only its end
// and its plan are read here, to send it while it lasts and to say so; the server checks Apple's signature.
export function applePurchase(jws: unknown): { jws: string; live: boolean; plan?: string } | null {
  if (typeof jws !== "string") return null;
  try {
    const part = jws.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const p = JSON.parse(atob(part + "=".repeat((4 - (part.length % 4)) % 4)));
    return { jws, live: !p.revocationDate && p.expiresDate > Date.now(), plan: PLANS[p.productId] };
  } catch {
    return null;
  }
}
