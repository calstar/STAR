/**
 * Shared UI for the STAR design tools.
 *
 * The server side of design sharing is already one implementation
 * (`lib/stardesign`); this is the client side of the same thing. See README.md
 * for what lives here, what deliberately does not, and how an app wires it up.
 */

export { Modal, useModalFocus } from './Modal';
export { ChangeModal } from './ChangeModal';
export {
  CheckoutControl,
  ReadOnlyNotice,
  CheckoutLostDialog,
  requestCheckoutNotifications,
} from './CheckoutControl';
export { useCheckout } from './useCheckout';
export { useTeamDesigns } from './useTeamDesigns';
export type { TeamDesigns } from './useTeamDesigns';
export { ReadOnlyProvider, useReadOnly, useDisabled } from './readOnly';
export { btn, primaryBtn, dangerBtn, warningBtn, successBtn, ghostBtn, relativeTime } from './theme';
export { getStoredTheme, getInitialTheme, applyTheme } from './colorScheme';
export type { Theme } from './colorScheme';
export { ThemeToggle } from './ThemeToggle';
export { SuiteSwitcher } from './SuiteSwitcher';
export { SUITE, SUITE_DOMAIN, SUITE_ENV, siblingUrl, suiteUrlsFrom } from './suite';
export type { SuiteApp, SuiteEntry, SuiteUrls, SuiteWhere } from './suite';
export { createDesignApi, keyOf, refOf, ApiError } from './api';
export type { Checkout, UseCheckoutOptions } from './useCheckout';
export type {
  AccessRequest,
  BrowseGroup,
  CheckoutState,
  DesignApi,
  DesignApiConfig,
  DesignMeta,
  DocRef,
  FeaturedState,
  MicroVersion,
  PayloadCodec,
  ReleaseVersion,
  TeamUser,
} from './api';
export { WARN_AT_S, secondsLeft, isExpiringSoon, shouldBeat, isUnexpectedLoss, mmss, isLocalHost } from './checkoutPolicy';
