import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useDarkMode } from "./hooks/use-dark-mode";
import {
  AuthenticateWithRedirectCallback,
  ClerkProvider,
  Show,
  GoogleOneTap,
  useAuth,
  useClerk,
  useOrganization,
  useOrganizationList,
  useUser,
} from "@clerk/react";
// Core 3 turned the default useSignIn/useSignUp into signals; the custom flow
// below wants the resource-shaped hooks, which ship under /legacy.
import { useSignIn, useSignUp } from "@clerk/react/legacy";
import { useSubscription } from "@clerk/react/experimental";
import { dark } from "@clerk/ui/themes";
import { arCheckout } from "./lib/clerk-ar";
import { useLang, setLang, t } from "./lib/i18n";
import { toggleDark } from "./lib/utils";
import { markSignup, detectSignup, startSignup, needsPhone, PHONE_COUNTRIES, toE164, latinDigits } from "./lib/signup";
import { onFreePlan, planInForce } from "./lib/commerce";
import { accountError } from "./lib/errors";
import { IconButton } from "./components/icon";
import { Star } from "./components/cycls-star";
import { Chat, type AccountInfo, type FilesPanelProps } from "./components/chat";
import { PublicHome } from "./components/public-home";
import { SharedView } from "./components/shared-view";
import { AudienceView } from "./components/audience-view";
import { ContactSales } from "./components/contact-sales";
import { useChat, AppConfig } from "./hooks/use-chat";
import { useFiles, useRefreshOnTurnEnd } from "./hooks/use-files";
import { useWorkspaces } from "./hooks/use-workspaces";
import { setActiveWorkspace, setAppleEntitlement } from "./hooks/use-auth-headers";
import { applePurchase } from "./lib/apple";
import { useUrlParam } from "./hooks/use-url-param";
import { ALL, complete, useAllPages } from "./hooks/use-all-pages";
import { usePostHogIdentify } from "./hooks/use-posthog-identify";
import { initAnalytics, setAgentDomain, track, register } from "./lib/analytics";
import { initAffiliate } from "./lib/affiliate";
import { setPeople, setRoster } from "./lib/people";

function filesPanelProps(f: ReturnType<typeof useFiles>, withShare: boolean, org?: { id: string; name: string } | null,
                         author?: Record<string, string | undefined>): FilesPanelProps {
  return {
    entries: f.entries, path: f.path, loading: f.loading,
    onNavigate: f.list,
    onReload: f.reload,
    onUpload: f.upload,
    onUploadBatch: f.uploadBatch,
    onMkdir: f.mkdir,
    onRename: f.rename,
    onDelete: f.remove,
    onOpenFile: f.openFile,
    readFile: f.readFile,
    writeFile: f.writeFile,
    writeNew: f.writeNew,
    newDesign: f.newDesign,
    exportDesign: f.exportDesign,
    brand: f.brand,
    fetchVersioned: f.fetchVersioned,
    videoEditor: f.videoEditor,
    officeEditor: f.officeEditor,
    designLive: f.designLive,
    listVersions: f.listVersions,
    versionBlob: f.versionBlob,
    versionPreview: f.versionPreview,
    restoreVersion: f.restoreVersion,
    deckOp: f.deckOp,
    comments: f.comments,
    pollsFor: withShare ? f.pollsFor : undefined,   // a poll runs through the deck's public link
    fetchConnector: f.fetchConnector,
    appData: f.appData,
    searchFiles: f.searchFiles,
    recentFiles: f.recentFiles,
    listFolders: f.listFolders,
    fileInfo: f.fileInfo,
    checkFile: f.checkFile,
    onShareFile: withShare ? (p: string, audience: string) => f.shareFile(p, audience, author) : undefined,
    onListTrash: f.listTrash,
    onRestoreTrash: f.restoreTrash,
    onPurgeTrash: f.purgeTrash,
    onEmptyTrash: f.emptyTrash,
    org: org ?? null,
  };
}

// Workspace selection lives above the remount boundary so switching remounts
// ChatApp with fresh chat/files state, same as the org switch. Persisted per org.
export type WorkspaceSelection = { id: string | null; switch: (id: string | null) => void };

function ChatAppKeyed({ config }: { config: AppConfig | null }) {
  const { organization, isLoaded } = useOrganization();
  const orgKey = organization?.id || "personal";
  const wsEnabled = !!config?.workspaces;
  const wsKey = (org: string) => `cycls_ws_${org}`;
  const [wsId, setWsId] = useState<string | null>(() => wsEnabled ? localStorage.getItem(wsKey(orgKey)) : null);
  const prevKey = useRef(orgKey);
  if (prevKey.current !== orgKey) {
    window.history.replaceState({}, "", window.location.pathname);
    prevKey.current = orgKey;
    setWsId(wsEnabled ? localStorage.getItem(wsKey(orgKey)) : null);
  }
  // Personal context has one workspace — never restore/persist a selection
  // (a stale team id in the personal bucket 404'd every request).
  const effectiveWs = organization ? wsId : null;
  setActiveWorkspace(wsEnabled ? effectiveWs : null);   // before children render/fetch
  const switchWorkspace = useCallback((id: string | null) => {
    if (!organization) { setWsId(null); return; }
    if (id) localStorage.setItem(wsKey(orgKey), id);
    else localStorage.removeItem(wsKey(orgKey));
    window.history.replaceState({}, "", window.location.pathname);
    setWsId(id);
  }, [orgKey, organization]);
  const workspace = useMemo<WorkspaceSelection | undefined>(
    () => wsEnabled ? { id: effectiveWs, switch: switchWorkspace } : undefined,
    [wsEnabled, effectiveWs, switchWorkspace]);
  if (!isLoaded) return null;
  const view = `${orgKey}:${effectiveWs || "personal"}`;
  return <ChatApp key={view} view={view} config={config} workspace={workspace} />;
}

function ChatApp({ config, workspace, view }: { config: AppConfig | null; workspace?: WorkspaceSelection; view: string }) {
  const chat = useChat();
  const { user } = useUser();
  const files = useFiles();
  useRefreshOnTurnEnd(files, chat.isStreaming);
  const { getToken, signOut, isLoaded: authLoaded, sessionClaims } = useAuth();
  const clerk = useClerk();
  const { organization, membership, memberships } = useOrganization(workspace ? { memberships: ALL } : {});
  const ws = useWorkspaces("", `${user?.id}:${organization?.id}`);
  const { userMemberships, setActive } = useOrganizationList({ userMemberships: ALL });
  useAllPages(memberships, userMemberships);
  const { data: subscription } = useSubscription({ for: organization ? "organization" : "user" });
  const lang = useLang();
  const [sales, setSales] = useState(false);   // an organization is asked for: it is set up with our team

  const subItem = planInForce(subscription?.subscriptionItems);
  // An iOS subscriber: the purchase their app saved to the profile goes with every request (render-time, like the
  // token), and the plan reads as the agent names its product (Web.iap). A person's, never an organization's.
  const apple = config?.iap && !organization ? applePurchase(user?.unsafeMetadata?.apple, config.iap.names) : null;
  setAppleEntitlement(apple?.live ? apple.jws : null);
  const orgSummary = organization ? {
    id: organization.id,
    name: organization.name,
    imageUrl: organization.imageUrl,
  } : undefined;

  useSignupDetect(user);
  useEffect(() => { if (user) void files.putMe(user.fullName, user.imageUrl); },
            [user?.id, user?.fullName, user?.imageUrl, organization?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  usePostHogIdentify(
    !!config?.analytics?.length,
    user,
    orgSummary,
    lang,
    sessionClaims?.pla as string | undefined,   // the token's plan claim
  );

  // Render-time, not an effect — child mount-effects fire requests before
  // parent effects would register the token getter.
  // `fresh` skips the cache, for the retry after a 401.
  const token = (fresh?: boolean) => getToken(fresh ? { skipCache: true } : undefined);
  chat.setGetToken(token);
  files.setGetToken(token);
  ws.setGetToken(token);

  // A persisted selection that no longer resolves falls back to personal.
  useEffect(() => {
    if (!workspace || !organization || !authLoaded) return;
    ws.list().then((rows) => {
      if (workspace.id && !rows.some((r) => r.id === workspace.id)) workspace.switch(null);
    }).catch(() => {});
  }, [workspace, organization?.id, authLoaded, ws.list]);   // eslint-disable-line react-hooks/exhaustive-deps

  useUrlParam("q", (q) => chat.send(q, undefined, "url_param"));

  // Restore ?id=<chat_id> on first load (once Clerk has settled). Also handle
  // ?fork=<user>/<token>: mint a deep-copy fork. Mutually exclusive with ?id=,
  // so kept as one effect rather than two useUrlParam calls.
  const chatRestored = useRef(false);
  useEffect(() => {
    if (chatRestored.current || !authLoaded) return;
    chatRestored.current = true;
    const stripParam = (k: string) => {
      const u = new URL(window.location.href);
      u.searchParams.delete(k);
      window.history.replaceState({}, "", u.toString());
    };
    const params = new URLSearchParams(window.location.search);
    const forkFrom = params.get("fork");
    if (forkFrom) {
      stripParam("fork");
      chat.notify({ type: "status", status: "Forking conversation…" });
      chat.forkShare(forkFrom).then(chat.loadChat).catch(() =>
        chat.notify({ type: "callout", callout: "Couldn't open this conversation — the share link may have been removed.", style: "error" }),
      );
      return;
    }
    const id = params.get("id");
    if (id) chat.loadChat(id).catch(() => stripParam("id"));
  }, [authLoaded, chat]);

  // Who shared it, shown on the shared page: a chat and a file carry the same.
  const authorFields = user ? {
    author_name: user.fullName || user.firstName || "",
    author_image_url: user.imageUrl,
    ...(organization && {
      author_org_name: organization.name,
      author_org_image_url: organization.imageUrl,
    }),
  } : {};
  const handleShare = async (audience: string = "public", id?: string) => await chat.share(audience, authorFields, id);

  // The organisation's members by account id: the workspace menu's member list, and the names a
  // design's history gives a teammate's change (the sign-in token carries none).
  const orgMembers = (memberships?.data || [])
    .map((m) => ({
      id: m.publicUserData?.userId || "",
      name: [m.publicUserData?.firstName, m.publicUserData?.lastName].filter(Boolean).join(" ")
        || m.publicUserData?.identifier || m.publicUserData?.userId || "",
      email: m.publicUserData?.identifier,
      image: m.publicUserData?.imageUrl,
      admin: m.role === "org:admin",
    }))
    .filter((m) => m.id);
  setPeople(orgMembers);
  // Who an open app is used by (cycls.ctx.user, cycls.people()). A name, never an email: without one set,
  // the part of the address before the @.
  const shortName = (full?: string, email?: string) => full || email?.split("@")[0] || undefined;
  const activeWs = workspace ? ws.workspaces.find((w) => w.id === workspace.id) || null : null;
  setRoster(user?.id ? {
    me: { id: user.id, name: shortName(user.fullName || user.firstName || "", user.primaryEmailAddress?.emailAddress),
          image: user.imageUrl },
    workspace: activeWs,
    org: orgMembers.map((m) => ({ id: m.id, image: m.image, admin: m.admin,
                                  name: shortName(m.name !== m.email ? m.name : "", m.email) || "" })),
    members: ws.members,
  } : null);

  const account: AccountInfo = {
    user: {
      id: user?.id,
      name: user?.fullName || user?.firstName || "",
      email: user?.primaryEmailAddress?.emailAddress || "",
      imageUrl: user?.imageUrl,
    },
    plan: apple?.live ? { name: apple.plan || t("appleSub"), paid: true }
      : subItem ? { name: subItem.plan.name, paid: subItem.plan.hasBaseFee } : undefined,
    freePlan: !!config?.plans && onFreePlan(subscription) && !apple?.live,   // an agent that sells plans, a payer on its free one
    apple: apple ? (apple.live ? "live" : "lapsed") : undefined,
    org: organization ? { id: organization.id, name: organization.name } : null,
    activeOrg: organization ? { id: organization.id, name: organization.name, imageUrl: organization.imageUrl, role: membership?.role } : undefined,
    orgs: (userMemberships?.data || []).map((m) => ({ id: m.organization.id, name: m.organization.name, imageUrl: m.organization.imageUrl })),
    onSignOut: () => signOut(),
    onManageAccount: () => clerk.openUserProfile(),
    onCreateOrg: () => { setSales(true); track("contact_sales_opened", { source: "create_org" }); },
    onManageOrg: () => clerk.openOrganizationProfile(),
    onSwitchOrg: (orgId: string | null) => setActive?.({ organization: orgId || null }),
    workspaces: workspace && organization ? {
      active: ws.workspaces.find((w) => w.id === workspace.id) || null,
      items: ws.workspaces,
      canCreate: config?.workspaces === "member" || membership?.role === "org:admin",
      isOrgAdmin: membership?.role === "org:admin",
      orgMembers,
      orgMembersComplete: complete(memberships),
      onSwitch: workspace.switch,
      onCreate: ws.create,
      onUpdate: ws.update,
      onDelete: ws.remove,
      fetchMembers: ws.members,
      onSetMember: ws.setMember,
      onRemoveMember: ws.removeMember,
      search: ws.search,
    } : undefined,
  };

  return (<>
    <Chat
      chat={chat}
      onShare={handleShare}
      files={filesPanelProps(files, true, organization ? { id: organization.id, name: organization.name } : null, authorFields)}
      account={account}
      config={config}
      view={`${user?.id}:${view}`}
    />
    {sales && <ContactSales onClose={() => setSales(false)} />}
  </>);
}

function ChatNoAuth({ config }: { config: AppConfig | null }) {
  const chat = useChat();
  const files = useFiles();
  useRefreshOnTurnEnd(files, chat.isStreaming);
  useUrlParam("q", (q) => chat.send(q, undefined, "url_param"));
  return <Chat chat={chat} files={filesPanelProps(files, false)} config={config} />;
}

function useSignupDetect(user: { id: string; createdAt?: Date | string | null; externalAccounts?: { provider: string }[] } | null | undefined) {
  // The OAuth provider is the method (google, apple); a password account never gets here fresh.
  useEffect(() => { detectSignup(user, user?.externalAccounts?.[0]?.provider); }, [user?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
}

const PERSIST_KEYS = ["q", "plans", "fork"] as const;
const ssKey = (k: string) => `cycls_${k}`;

// OAuth leaves the page entirely, so where to come back to has to survive the
// round trip. Signing in from a share link must land back on that link, not "/".
const RETURN_KEY = "cycls_return_to";

// Clerk sends a sign-up it holds open (the phone still to add) back to `…#/continue`: from Google or Apple through
// /sso-callback, from One Tap through the provider's signUpUrl. That page opens the sign-in card on the phone step.
const continuing = () => window.location.hash.startsWith("#/continue");
const here = () => window.location.pathname + window.location.search;

// One Tap reaches it on the page it was tapped on: only the hash changes, nothing loads again.
function useContinuing() {
  const [on, setOn] = useState(continuing);
  useEffect(() => {
    const look = () => { if (continuing()) setOn(true); };
    window.addEventListener("hashchange", look);
    return () => window.removeEventListener("hashchange", look);
  }, []);
  return on;
}

function stashParams(returnTo?: string) {
  const params = new URLSearchParams(window.location.search);
  for (const k of PERSIST_KEYS) {
    const v = params.get(k);
    if (v) sessionStorage.setItem(ssKey(k), v);
  }
  if (returnTo) sessionStorage.setItem(RETURN_KEY, returnTo);
}

function popParams(): string {
  const back = sessionStorage.getItem(RETURN_KEY);
  if (back) { sessionStorage.removeItem(RETURN_KEY); return back; }
  const params = new URLSearchParams();
  for (const k of PERSIST_KEYS) {
    const v = sessionStorage.getItem(ssKey(k));
    if (v) { params.set(k, v); sessionStorage.removeItem(ssKey(k)); }
  }
  return params.toString() ? `/?${params}` : "/";
}

function SharedViewAuthed({ agent, oneTap }: { agent?: string; oneTap?: boolean }) {
  const { getToken, isLoaded, isSignedIn } = useAuth();
  // Share URL: /shared/<subject>/<token>. Subject is `<org_id>:<user_id>` for
  // org-context owners, plain `<user_id>` otherwise. Mint the viewer's token
  // for the share's org so the audience check passes regardless of which org
  // the viewer currently has active.
  const subject = window.location.pathname.split("/")[2] || "";
  const orgId = subject.includes(":") ? subject.split(":")[0] : null;
  // Someone outside that org can't have its token: they go as themselves, so the server can say the
  // link isn't theirs instead of asking them, already signed in, to sign in again.
  const fetchToken = useCallback(async () => {
    if (orgId) try { const tk = await getToken({ organizationId: orgId }); if (tk) return tk; } catch { /* not a member */ }
    try { return await getToken(); } catch { return null; }
  }, [getToken, orgId]);
  // An org-scoped share is unreadable until we know who the viewer is; without
  // this the page just said "private or expired" and left them there. Same
  // sign-in surface as the app — email/password lands the session in place and
  // the share loads without a navigation; OAuth returns to this exact link.
  const [signingIn, setSigningIn] = useState(false);
  const cont = useContinuing();
  useSessionElsewhere();
  if (!isLoaded) return null;
  if ((signingIn || cont) && !isSignedIn) return <CustomSignIn returnTo={window.location.href} />;
  // One Tap, as on the home page, brings a visitor back to this share signed in.
  return (
    <>
      {oneTap && !isSignedIn && (
        <GoogleOneTap signInForceRedirectUrl={window.location.href} signUpForceRedirectUrl={window.location.href} />
      )}
      <SharedView getToken={fetchToken} signedIn={!!isSignedIn} agent={agent}
                  onSignIn={() => setSigningIn(true)} />
    </>
  );
}

// Clerk tells other tabs about a sign-out, never a sign-in: a page that loaded signed out stays so after the person
// signs in elsewhere (another tab, another cycls.ai agent, One Tap), and signing in here is refused, `session_exists`.
// Back in view, a signed-out page asks Clerk for that session and moves to it.
function useSessionElsewhere() {
  const clerk = useClerk();
  useEffect(() => {
    let last = 0;
    const look = async () => {
      if (document.visibilityState !== "visible" || clerk.session || Date.now() - last < 5000) return;
      last = Date.now();
      try {
        const session = (await clerk.client?.reload())?.lastActiveSessionId;
        if (session) await clerk.setActive({ session });
      } catch { /* offline, or signed out after all */ }
    };
    document.addEventListener("visibilitychange", look);
    window.addEventListener("focus", look);
    window.addEventListener("pageshow", look);   // Back, restoring a page the browser kept
    return () => {
      document.removeEventListener("visibilitychange", look);
      window.removeEventListener("focus", look);
      window.removeEventListener("pageshow", look);
    };
  }, [clerk]);
}

function SSOCallback() {
  const dest = popParams();
  return (
    <AuthenticateWithRedirectCallback
      signInForceRedirectUrl={dest}
      signUpForceRedirectUrl={dest}
      continueSignUpUrl={`${dest.split("#")[0]}#/continue`}
    />
  );
}

function CustomSignIn({ returnTo }: { returnTo?: string } = {}) {
  const { isLoaded, signIn, setActive } = useSignIn();
  const { signUp, setActive: setSignUpActive } = useSignUp();
  const { client } = useClerk();
  const lang = useLang();
  const isAr = lang === "ar";
  const isDark = useDarkMode();
  useLiquidGlass("#signin-card", "#satin", isDark);
  const lastStrategy = client?.lastAuthenticationStrategy;
  const [isLoading, setIsLoading] = useState<string | false>(false);
  const [error, setError] = useState("");
  const [noticeProvider, setNoticeProvider] = useState("");
  const [mode, setMode] = useState<"sign-in" | "sign-up" | "forgot-password">("sign-in");
  const [step, setStep] = useState<"form" | "verify" | "phone" | "phone_code">("form");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [region, setRegion] = useState("SA");    // a country, not a code: +1 is the US and Canada both
  const [phone, setPhone] = useState("");        // the local number, as typed
  const [sentTo, setSentTo] = useState("");
  const [resent, setResent] = useState(false);

  const toPhone = (su: { phoneNumber: string | null }) => {
    setError("");
    setCode("");
    const given = su.phoneNumber;
    const known = given && [...PHONE_COUNTRIES].sort((a, b) => b[1].length - a[1].length).find(([, c]) => given.startsWith(`+${c}`));
    if (known) { setRegion(known[0]); setPhone(given.slice(known[1].length + 1)); }
    else if (given) setPhone(given);
    setMode("sign-up");
    setStep("phone");
  };

  // Back from Google, Apple or One Tap with the phone still to add: straight to that step.
  const cont = useContinuing();
  useEffect(() => {
    if (!isLoaded || !cont) return;
    history.replaceState(null, "", here());
    if (signUp && needsPhone(signUp)) toPhone(signUp);
  }, [isLoaded, cont]);   // eslint-disable-line react-hooks/exhaustive-deps

  if (!isLoaded) return null;

  const resetForm = () => {
    setError("");
    setStep("form");
    setEmail("");
    setPassword("");
    setCode("");
    setNewPassword("");
  };

  const switchMode = (m: "sign-in" | "sign-up" | "forgot-password") => {
    resetForm();
    setMode(m);
    if (m === "sign-up") startSignup({ source: "auth_screen" });
  };

  const inAppBrowser = (() => {
    const ua = navigator.userAgent;
    if (/FBAN|FBIOS|FB_IAB/i.test(ua)) return "Facebook";
    if (/Instagram/i.test(ua)) return "Instagram";
    if (/LinkedInApp/i.test(ua)) return "LinkedIn";
    if (/Snapchat/i.test(ua)) return "Snapchat";
    if (/Twitter/i.test(ua)) return "Twitter";
    if (/TikTok|trill/i.test(ua)) return "TikTok";
    return null;
  })();

  const handleOAuth = async (strategy: "oauth_google" | "oauth_apple") => {
    if (inAppBrowser) {
      const provider = strategy === "oauth_google" ? "Google" : "Apple";
      setNoticeProvider(provider);
      return;
    }
    try {
      setIsLoading(strategy);
      setError("");
      track(mode === "sign-up" ? "sign_up_attempted" : "sign_in_attempted", { method: strategy, step: "oauth_redirect" });
      stashParams(returnTo);
      const params = new URLSearchParams(window.location.search);
      const redirectUrlComplete = returnTo ?? (params.toString() ? `/?${params}` : "/");
      await signUp!.authenticateWithRedirect({
        strategy,
        redirectUrl: "/sso-callback",
        redirectUrlComplete,
      });
    } catch (err: unknown) {
      if (await signedInAlready(err)) return;
      setError(accountError(err, "oauth"));
      setIsLoading(false);
    }
  };

  // Signed in already, elsewhere in this browser: Clerk refuses a second sign-in. Its own sign-in moves to the
  // session that is there instead of saying so; this one does too, and reloads the page if it can't.
  const signedInAlready = async (err: unknown) => {
    const e = (err as { errors?: { code?: string; meta?: { sessionId?: string } }[] })?.errors?.[0];
    if (e?.code !== "session_exists" && e?.code !== "identifier_already_signed_in") return false;
    const session = e.meta?.sessionId ?? client?.lastActiveSessionId;
    try {
      if (session) { await setActive!({ session }); return true; }
    } catch { /* the reload below */ }
    window.location.reload();
    return true;
  };

  // `where` names the step for the reference a failure shows (lib/errors); the person reads our words.
  const runAuth = async (e: React.FormEvent, where: string, op: () => Promise<void>) => {
    e.preventDefault();
    try {
      setIsLoading("form");
      setError("");
      await op();
    } catch (err: unknown) {
      if (!(await signedInAlready(err))) setError(accountError(err, where));
    } finally {
      setIsLoading(false);
    }
  };

  const handleSignIn = (e: React.FormEvent) => runAuth(e, "sign_in", async () => {
    track("sign_in_attempted", { method: "password", step: "form" });
    const result = await signIn!.create({ identifier: email, password });
    if (result.status === "complete") await setActive!({ session: result.createdSessionId });
    else if (result.status === "needs_first_factor") setStep("verify");
    else throw new Error(`sign-in ${result.status}`);   // a step this page has no screen for
  });

  const handleSignInVerify = (e: React.FormEvent) => runAuth(e, "sign_in_code", async () => {
    track("sign_in_attempted", { method: "email_code", step: "verify" });
    const result = await signIn!.attemptFirstFactor({ strategy: "email_code", code });
    if (result.status === "complete") await setActive!({ session: result.createdSessionId });
    else throw new Error(`sign-in ${result.status}`);
  });

  const handleSignUp = (e: React.FormEvent) => runAuth(e, "sign_up", async () => {
    track("sign_up_attempted", { method: "password", step: "form" });
    const result = await signUp!.create({ emailAddress: email, password });
    if (result.status === "complete") {
      markSignup("password", result.createdUserId);
      await setSignUpActive!({ session: result.createdSessionId });
    } else if (needsPhone(result)) {
      toPhone(result);
    } else {
      await signUp!.prepareEmailAddressVerification({ strategy: "email_code" });
      setStep("verify");
    }
  });

  const handleSignUpVerify = (e: React.FormEvent) => runAuth(e, "sign_up_code", async () => {
    track("sign_up_attempted", { method: "email_code", step: "verify" });
    const result = await signUp!.attemptEmailAddressVerification({ code });
    if (result.status === "complete") {
      markSignup("email_code", result.createdUserId);
      await setSignUpActive!({ session: result.createdSessionId });
    } else if (needsPhone(result)) toPhone(result);
    else throw new Error(`sign-up ${result.status}`);
  });

  // Clerk asks for the phone only while its phone requirement is on; the code goes out from our SMS relay.
  const handlePhone = (e: React.FormEvent) => runAuth(e, "phone", async () => {
    track("sign_up_attempted", { method: "phone", step: "phone" });
    const number = toE164(dialCode, phone);
    const su = await signUp!.update({ phoneNumber: number, locale: lang });
    await su.preparePhoneNumberVerification({ strategy: "phone_code" });
    setSentTo(number);
    setCode("");
    setResent(false);
    setStep("phone_code");
  });

  const handlePhoneCode = (e: React.FormEvent) => runAuth(e, "phone_code", async () => {
    track("sign_up_attempted", { method: "phone", step: "phone_code" });
    const result = await signUp!.attemptPhoneNumberVerification({ code });
    if (result.status !== "complete") throw new Error(`sign-up ${result.status}`);
    // Google and Apple count on their first load (detectSignup); a form sign-up counts here
    if (result.verifications.externalAccount?.status !== "verified") {
      markSignup(result.verifications.emailAddress?.status === "verified" ? "email_code" : "password", result.createdUserId);
    }
    await setSignUpActive!({ session: result.createdSessionId });
  });

  const resendCode = async () => {
    setError("");
    try {
      await signUp!.preparePhoneNumberVerification({ strategy: "phone_code" });
      setResent(true);
      setTimeout(() => setResent(false), 30_000);   // each send is a paid SMS
    } catch (err) {
      setError(accountError(err, "phone_resend"));
    }
  };

  const handleForgotPassword = (e: React.FormEvent) => runAuth(e, "reset", async () => {
    await signIn!.create({ strategy: "reset_password_email_code", identifier: email });
    setStep("verify");
  });

  const handleResetVerify = (e: React.FormEvent) => runAuth(e, "reset_code", async () => {
    const result = await signIn!.attemptFirstFactor({ strategy: "reset_password_email_code", code, password: newPassword });
    if (result.status === "complete") await setActive!({ session: result.createdSessionId });
    else throw new Error(`sign-in ${result.status}`);
  });

  const inputClass = "w-full rounded-xl border border-border bg-background/40 px-4 py-3 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-ring";
  const submitClass = "flex w-full items-center justify-center rounded-xl border border-border bg-background/40 px-4 py-3 text-sm font-medium text-foreground hover:bg-secondary transition-colors disabled:opacity-50 cursor-pointer";

  type Field = { type: string; placeholder: string; value: string; set: (v: string) => void; autoComplete: string };
  const fields: Record<string, Field> = {
    email:        { type: "email",    placeholder: t("email"),            value: email,       set: setEmail,       autoComplete: "email" },
    passwordIn:   { type: "password", placeholder: t("password"),         value: password,    set: setPassword,    autoComplete: "current-password" },
    passwordUp:   { type: "password", placeholder: t("password"),         value: password,    set: setPassword,    autoComplete: "new-password" },
    newPassword:  { type: "password", placeholder: t("newPassword"),      value: newPassword, set: setNewPassword, autoComplete: "new-password" },
    code:         { type: "text",     placeholder: t("verificationCode"), value: code,        set: (v) => setCode(latinDigits(v)), autoComplete: "one-time-code" },
  };
  const onPhone = step === "phone" || step === "phone_code";
  const flag = (r: string) => String.fromCodePoint(...[...r].map((c) => 0x1f1a5 + c.charCodeAt(0)));
  const dialCode = PHONE_COUNTRIES.find(([r]) => r === region)?.[1] ?? "966";
  // The picker's list: every country by its name in the reader's language, Saudi first
  const countries = () => {
    const names = new Intl.DisplayNames([lang], { type: "region" }), order = new Intl.Collator(lang);
    return PHONE_COUNTRIES.map(([r, c]) => ({ r, c, name: names.of(r) ?? r }))
      .sort((a, b) => Number(b.r === "SA") - Number(a.r === "SA") || order.compare(a.name, b.name));
  };

  const renderForm = (fs: Field[], submit: string, handler: (e: React.FormEvent) => Promise<void>, opts?: { captcha?: boolean; below?: React.ReactNode }) => (
    <form onSubmit={handler} className="space-y-3">
      {fs.map((f, i) => (
        <input
          key={i}
          type={f.type}
          placeholder={f.placeholder}
          value={f.value}
          onChange={(e) => f.set(e.target.value)}
          className={inputClass}
          required
          autoComplete={f.autoComplete}
        />
      ))}
      {opts?.captcha && <div id="clerk-captcha" />}
      <button type="submit" disabled={!!isLoading} className={submitClass}>{submit}</button>
      {opts?.below}
    </form>
  );

  return (
    <div className="relative flex h-dvh w-full flex-col overflow-hidden bg-background">
      <Satin tone={isDark ? "" : "-light"} />
      <div className="fixed top-0 right-0 z-10 p-4 flex items-center gap-1" dir="ltr">
        <button
          onClick={() => {
            const next = isAr ? "en" : "ar";
            setLang(next);
            track("language_changed", { to: next, source: "sign_in" });
          }}
          className="text-muted-foreground hover:text-foreground hover:bg-secondary/80 rounded-lg p-2 transition-colors cursor-pointer"
          aria-label="Toggle language"
        >
          <span className="text-xs font-medium w-4 h-4 flex items-center justify-center">{isAr ? "En" : "عربي"}</span>
        </button>
        {!returnTo && <IconButton name="moon" onClick={() => toggleDark("sign_in")} label="Toggle theme" />}
      </div>
      <main className="relative flex flex-1 flex-col items-center justify-center px-4 py-16">
        <div className="w-full max-w-sm">
          {/* The three Cycls stars, still: the backdrop is what moves */}
          <div className="mb-8 flex justify-center gap-1 text-foreground" dir="ltr">
            <Star size={26} /><Star size={26} /><Star size={26} hollow />
          </div>

          {/* Card */}
          {/* `!` where liquidGL writes inline styles: the edge and the shadow stay ours, and the form stays clickable */}
          <div id="signin-card" className="relative z-10 rounded-2xl border border-foreground/10! bg-background/12 p-8 shadow-[0_4px_16px_rgb(0_0_0/0.07)]! backdrop-blur-sm pointer-events-auto!">
            <div className="text-center mb-6">
              <h1 className="font-display text-foreground text-xl font-semibold tracking-tight">
                {t("welcomeTo")}
              </h1>
              <p className="text-muted-foreground text-sm mt-1.5">
                {step === "phone" ? t("addPhone")
                  : step === "phone_code" ? t("phoneCodeSent").replace("{phone}", `⁦${sentTo}⁩`)
                  : t("signInToContinue")}
              </p>
            </div>

            {noticeProvider && inAppBrowser && (
              <div className="rounded-lg bg-amber-500/10 border border-amber-500/20 px-4 py-3 text-sm text-amber-600 dark:text-amber-400 mb-4">
                {t("openInBrowser").replace("{provider}", noticeProvider).replace("{app}", inAppBrowser)}
              </div>
            )}

            {error && (
              <div className="rounded-lg bg-red-500/10 border border-red-500/20 px-4 py-3 text-sm text-red-500 mb-4">
                {error}
              </div>
            )}

            {/* OAuth buttons: not while a sign-up waits on its phone */}
            {!onPhone && (<>
            <div className="space-y-3">
              <div className={`relative${isLoading ? " opacity-50" : ""} transition-opacity`}>
                {lastStrategy === "oauth_google" && (
                  <span className="absolute top-0 -translate-y-1/2 inset-x-0 flex justify-center">
                    <span className="bg-card text-muted-foreground text-[10px] leading-none px-2 py-0.5 rounded-full">{t("lastUsed")}</span>
                  </span>
                )}
                <button
                  onClick={() => handleOAuth("oauth_google")}
                  disabled={!!isLoading}
                  className={`flex w-full items-center justify-center gap-3 rounded-xl border bg-background/40 px-4 py-3 text-sm font-medium text-foreground hover:bg-secondary transition-colors cursor-pointer ${lastStrategy === "oauth_google" ? "border-foreground/30" : "border-border"}`}
                >
                  <svg className="size-4" viewBox="0 0 24 24">
                    <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z" />
                    <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
                    <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" />
                    <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" />
                  </svg>
                  {isLoading === "oauth_google" ? t("connecting") : t("continueWithGoogle")}
                </button>
              </div>

              <div className={`relative${isLoading ? " opacity-50" : ""} transition-opacity`}>
                {lastStrategy === "oauth_apple" && (
                  <span className="absolute top-0 -translate-y-1/2 inset-x-0 flex justify-center">
                    <span className="bg-card text-muted-foreground text-[10px] leading-none px-2 py-0.5 rounded-full">{t("lastUsed")}</span>
                  </span>
                )}
                <button
                  onClick={() => handleOAuth("oauth_apple")}
                  disabled={!!isLoading}
                  className={`flex w-full items-center justify-center gap-3 rounded-xl border bg-background/40 px-4 py-3 text-sm font-medium text-foreground hover:bg-secondary transition-colors cursor-pointer ${lastStrategy === "oauth_apple" ? "border-foreground/30" : "border-border"}`}
                >
                  <svg className="size-4" viewBox="0 0 24 24" fill="currentColor">
                    <path d="M17.05 20.28c-.98.95-2.05.88-3.08.4-1.09-.5-2.08-.48-3.24 0-1.44.62-2.2.44-3.06-.4C2.79 15.25 3.51 7.59 9.05 7.31c1.35.07 2.29.74 3.08.8 1.18-.24 2.31-.93 3.57-.84 1.51.12 2.65.72 3.4 1.8-3.12 1.87-2.38 5.98.48 7.13-.57 1.5-1.31 2.99-2.54 4.09zM12.03 7.25c-.15-2.23 1.66-4.07 3.74-4.25.29 2.58-2.34 4.5-3.74 4.25z" />
                  </svg>
                  {isLoading === "oauth_apple" ? t("connecting") : t("continueWithApple")}
                </button>
              </div>
            </div>

            <div className="mt-6 flex items-center gap-3">
              <div className="h-px flex-1 bg-border" />
              <span className="text-xs text-muted-foreground">{t("or")}</span>
              <div className="h-px flex-1 bg-border" />
            </div>
            </>)}

            {/* Email/password forms */}
            <div className={onPhone ? "" : "mt-6"}>
              {mode === "sign-in"        && step === "form"   && renderForm([fields.email, fields.passwordIn], t("signIn"),        handleSignIn,       { below: <button type="button" onClick={() => switchMode("forgot-password")} className="w-full text-center text-xs text-muted-foreground hover:text-foreground transition-colors cursor-pointer">{t("forgotPassword")}</button> })}
              {mode === "sign-in"        && step === "verify" && renderForm([fields.code],                     t("signIn"),        handleSignInVerify)}
              {mode === "sign-up"        && step === "form"   && renderForm([fields.email, fields.passwordUp], t("signUp"),        handleSignUp,       { captcha: true })}
              {mode === "sign-up"        && step === "verify" && renderForm([fields.code],                     t("signUp"),        handleSignUpVerify)}
              {mode === "forgot-password" && step === "form"  && renderForm([fields.email],                    t("sendCode"),      handleForgotPassword)}
              {mode === "forgot-password" && step === "verify"&& renderForm([fields.code, fields.newPassword], t("resetPassword"), handleResetVerify)}
              {step === "phone" && (
                <form onSubmit={handlePhone} className="space-y-3">
                  {/* The picker shows the flag and code; its list, the countries' names */}
                  <div className="flex gap-2" dir="ltr">
                    <label className={`${inputClass.replace("w-full ", "")} relative flex shrink-0 items-center gap-1.5`}>
                      <span>{flag(region)} +{dialCode}</span>
                      <select value={region} onChange={(e) => setRegion(e.target.value)} aria-label={t("countryCode")}
                              className="absolute inset-0 cursor-pointer opacity-0">
                        {countries().map(({ r, c, name }) => <option key={r} value={r}>{flag(r)} {name} +{c}</option>)}
                      </select>
                    </label>
                    <input type="tel" inputMode="tel" autoComplete="tel-national" placeholder={t("phoneNumber")} value={phone}
                           onChange={(e) => setPhone(latinDigits(e.target.value))} className={inputClass} required autoFocus />
                  </div>
                  <button type="submit" disabled={!!isLoading} className={submitClass}>{t("sendCode")}</button>
                </form>
              )}
              {step === "phone_code" && renderForm([fields.code],  t("verify"),   handlePhoneCode, { below: (
                <div className="flex justify-between text-xs text-muted-foreground">
                  <button type="button" onClick={resendCode} disabled={resent} className="hover:text-foreground transition-colors cursor-pointer disabled:cursor-default disabled:opacity-60">
                    {resent ? t("codeResent") : t("resendCode")}
                  </button>
                  <button type="button" onClick={() => setStep("phone")} className="hover:text-foreground transition-colors cursor-pointer">{t("changeNumber")}</button>
                </div>
              ) })}
            </div>

            {/* Mode toggle links */}
            <div className="mt-4 text-center text-xs text-muted-foreground">
              {mode === "sign-in" && (
                <button onClick={() => switchMode("sign-up")} className="hover:text-foreground transition-colors cursor-pointer">
                  {t("noAccount")} <span className="font-medium">{t("signUp")}</span>
                </button>
              )}
              {mode === "sign-up" && (
                <button onClick={() => switchMode("sign-in")} className="hover:text-foreground transition-colors cursor-pointer">
                  {t("hasAccount")} <span className="font-medium">{t("signIn")}</span>
                </button>
              )}
              {mode === "forgot-password" && (
                <button onClick={() => switchMode("sign-in")} className="hover:text-foreground transition-colors cursor-pointer">
                  {t("backToSignIn")}
                </button>
              )}
            </div>
          </div>

          <p className="mt-6 text-center text-xs text-muted-foreground">
            {t("termsOfService").split(/\[(.+?)\]/).map((s, i) => i % 2 ? (
              <a key={i} href={`https://cycls.com/${isAr ? "ar/" : ""}legal/${i === 1 ? "terms-of-use" : "privacy-policy"}`}
                 target="_blank" rel="noopener noreferrer" className="whitespace-nowrap text-foreground underline underline-offset-2 hover:opacity-80">{s}</a>
            ) : s)}
          </p>
        </div>
      </main>
    </div>
  );
}

// The sign-in page's backdrop, Cycls's satin: a seamless loop played at three quarters of its speed, WebM with an MP4
// for older Safari, and its own light files rather than a filter, since the glass reads the raw video. The still is the
// loop's first frame; it shows first and stays when motion is reduced, data is saved or the video can't play.
function Satin({ tone }: { tone: string }) {
  const [playing, setPlaying] = useState(false);
  const still = useMemo(() => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
    || (navigator as { connection?: { saveData?: boolean } }).connection?.saveData, []);
  return (
    <div id="satin" aria-hidden className="pointer-events-none absolute inset-0">
      <img src={`/signin/satin${tone}.jpg`} alt="" className="absolute inset-0 size-full object-cover" />
      {!still && (
        <video key={tone} autoPlay muted loop playsInline onPlaying={() => setPlaying(true)}
               onLoadedMetadata={(e) => { e.currentTarget.playbackRate = 0.75; }}
               className={`absolute inset-0 size-full object-cover transition-opacity duration-1000 ${playing ? "opacity-100" : "opacity-0"}`}>
          <source src={`/signin/satin${tone}.webm`} type="video/webm" />
          <source src={`/signin/satin${tone}.mp4`} type="video/mp4" />
        </video>
      )}
    </div>
  );
}

// The sign-in card is liquid glass: liquidGL (no dependencies, loaded only here) refracts the satin beneath it. Until
// it runs, or where it can't, the card's own classes are frosted glass. It reads the backdrop once, so a new theme
// makes a new lens.
function useLiquidGlass(target: string, backdrop: string, theme: unknown) {
  useEffect(() => {
    let lens: unknown, gone = false;
    import("liquid-gl").then(({ default: liquidGL }) => {
      if (!gone) lens = liquidGL({ target, snapshot: backdrop, resolution: 2, refraction: 0.01, bevelDepth: 0.08,
                                   bevelWidth: 0.15, frost: 0, shadow: false, specular: true, reveal: "none" });
    }).catch(() => {});
    return () => { gone = true; ([] as { destroy?: () => void }[]).concat(lens as never ?? []).forEach((l) => l?.destroy?.()); };
  }, [target, backdrop, theme]);
}

export default function App() {
  const isDark = useDarkMode();
  const lang = useLang();
  const inlined = (window as any).__CONFIG__;
  const [config, setConfig] = useState<AppConfig | null>(inlined || null);
  const [loading, setLoading] = useState(!inlined);

  useEffect(() => {
    if (!inlined) {
      fetch("/config")
        .then((r) => r.json())
        .then((c) => setConfig(c))
        .catch(() => {})
        .finally(() => setLoading(false));
    }
  }, []);

  useEffect(() => {
    if (config?.analytics?.length) {
      initAnalytics(config.analytics);
      setAgentDomain(config.name);
    }
  }, [config?.analytics, config?.name]);

  // Affiliate/referral tracking — loads the provider so an incoming ?via= is
  // captured and convert() can fire on checkout.
  useEffect(() => {
    if (config?.affiliate) initAffiliate(config.affiliate);
  }, [config?.affiliate]);

  useEffect(() => {
    register({ theme: isDark ? "dark" : "light", language: lang });
  }, [isDark, lang]);

  const clerkKey = config?.auth ? (import.meta.env.VITE_CLERK_PUBLISHABLE_KEY || config?.pk) : null;

  // A deck's public link with ?vote=1: the audience's side of a live poll (anonymous).
  if (window.location.pathname.startsWith("/shared/") && new URLSearchParams(window.location.search).get("vote") === "1") {
    return <AudienceView />;
  }
  if (window.location.pathname.startsWith("/shared/")) {
    if (loading) return null;
    const agent = config?.pass_metadata?.[lang]?.name || config?.pass_metadata?.en?.name;
    // Org-scoped shares need the viewer's bearer (see shared-view.tsx). Wrap
    // in ClerkProvider so signed-in viewers can attach a token; anonymous
    // visitors still see public shares without auth.
    if (!clerkKey) return <SharedView agent={agent} />;
    return (
      <ClerkProvider publishableKey={clerkKey} appearance={{ theme: isDark ? dark : undefined }} signUpUrl={here()}>
        <SharedViewAuthed agent={agent} oneTap={config?.one_tap} />
      </ClerkProvider>
    );
  }

  if (loading) return null;

  if (!clerkKey) {
    return <ChatNoAuth config={config} />;
  }

  if (window.location.pathname === "/sso-callback") {
    return (
      <ClerkProvider publishableKey={clerkKey}>
        <SSOCallback />
      </ClerkProvider>
    );
  }

  return (
    <ClerkProvider publishableKey={clerkKey} appearance={{ theme: isDark ? dark : undefined }} localization={lang === "ar" ? arCheckout : undefined}
                   signUpUrl={here()}>
      <Show when="signed-in">
        <ChatAppKeyed config={config} />
      </Show>
      <Show when="signed-out">
        <PublicGate config={config} />
      </Show>
    </ClerkProvider>
  );
}

// No sign-in wall: signed-out visitors get the explorable public shell and
// meet CustomSignIn only when they act (send, fork, the header button). URLs
// that already carry intent (?fork= from "continue this conversation", ?q=
// auto-send, ?plans=) go straight to sign-in — the wall was the right page
// for those.
function PublicGate({ config }: { config: AppConfig | null }) {
  const [signingIn, setSigningIn] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    return params.has("fork") || params.has("q") || params.has("plans");
  });
  const cont = useContinuing();
  useSessionElsewhere();
  if (signingIn || cont) return <CustomSignIn />;
  return (
    <>
      {config?.one_tap && <GoogleOneTap />}
      <PublicHome config={config} onSignIn={() => setSigningIn(true)} />
    </>
  );
}
