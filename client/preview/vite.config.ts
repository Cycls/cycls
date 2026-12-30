// The preview's server: the app's own config, with Clerk answered by preview/clerk*.tsx
import { mergeConfig } from "vite";
import { fileURLToPath } from "node:url";
import base from "../vite.config";

const here = (p: string) => fileURLToPath(new URL(p, import.meta.url));
export default mergeConfig(base, {
  resolve: { alias: [
    { find: /^@clerk\/react\/experimental$/, replacement: here("./clerk-experimental.tsx") },
    { find: /^@clerk\/react$/, replacement: here("./clerk.tsx") },
  ] },
  // the live agent's examples, for the ideas window (it sends no CORS headers); Fatimah from the brand folder
  server: { proxy: { "/examples": { target: "https://super.cycls.ai", changeOrigin: true } }, fs: { allow: ["..", "../../../brand/fonts"] } },
});
