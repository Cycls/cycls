// @clerk/react/experimental in the preview: the plans and subscription preview/billing.ts holds; checkout does nothing.
import type { ReactNode } from "react";
import { PLANS, subscription } from "./billing";

const Pass = ({ children }: { children?: ReactNode }) => <>{children}</>;
export const usePlans = () => ({ data: PLANS, isLoading: false });
export const useSubscription = () => ({ data: subscription });
export const CheckoutButton = Pass;
export const SubscriptionDetailsButton = Pass;
export const PaymentElementProvider = Pass;
export const PaymentElement = () => null;
export const usePaymentElement = () => ({ submit: async () => ({ data: null, error: null }), isFormReady: false });
