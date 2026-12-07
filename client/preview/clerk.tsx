// @clerk/react in the preview: the person signed in, no organization, billing as preview/billing.ts says.
import type { ReactNode } from "react";
import { subscription } from "./billing";

const user = {
  id: "u_me", fullName: "محمد", firstName: "محمد", imageUrl: "", primaryEmailAddressId: "e1",
  primaryEmailAddress: { id: "e1", emailAddress: "you@example.com" }, emailAddresses: [{ id: "e1", emailAddress: "you@example.com" }],
  externalAccounts: [], passwordEnabled: false, getPaymentMethods: async () => ({ data: [] }),
  update: async () => {}, setProfileImage: async () => {},
};
const clerk = {
  billing: { getSubscription: async () => subscription, getStatements: async () => ({ data: [] }), getPaymentAttempts: async () => ({ data: [] }) },
  session: null, openUserProfile() {},
};

export const useUser = () => ({ user, isLoaded: true, isSignedIn: true });
export const useClerk = () => clerk;
export const useOrganization = () => ({ organization: null, membership: null, memberships: null, isLoaded: true });
export const useReverification = <T,>(fn: T) => fn;
export const Show = ({ children }: { children: ReactNode }) => <>{children}</>;
