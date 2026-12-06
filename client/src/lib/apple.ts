// An Apple purchase as the iOS app saves it to the profile (unsafe_metadata.apple): Apple's signed JWS. Only its end
// and its product are read here, to send it while it lasts and to name its plan as the agent does (Web.iap's names);
// the server checks Apple's signature.
export function applePurchase(jws: unknown, names?: Record<string, string>): { jws: string; live: boolean; plan?: string } | null {
  if (typeof jws !== "string") return null;
  try {
    const part = jws.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const p = JSON.parse(atob(part + "=".repeat((4 - (part.length % 4)) % 4)));
    return { jws, live: !p.revocationDate && p.expiresDate > Date.now(), plan: names?.[p.productId] };
  } catch {
    return null;
  }
}
