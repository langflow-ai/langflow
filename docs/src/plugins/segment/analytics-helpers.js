/**
 * Get common properties that should be included in all events
 */
export function getCommonProperties() {
  if (typeof window === 'undefined' || !window.digitalData?.commonProperties) {
    return {};
  }

  return {
    productTitle: window.digitalData.commonProperties.productTitle,
    productCode: window.digitalData.commonProperties.productCode,
    productCodeType: window.digitalData.commonProperties.productCodeType,
    UT30: window.digitalData.commonProperties.UT30,
    instanceId: window.digitalData.commonProperties.instanceId,
    subscriptionId: window.digitalData.commonProperties.subscriptionId,
    productPlanName: window.digitalData.commonProperties.productPlanName,
    productPlanType: window.digitalData.commonProperties.productPlanType,
  };
}

/**
 * userId the docs used to send for every reader. It is not a real IBMid nor a
 * registered realm, so IBM's pipeline drops these events before Amplitude.
 * Returning readers still have it stored in the browser.
 */
const LEGACY_ANONYMOUS_USER_ID = 'IBMid-ANONYMOUS';

const READY_POLL_MS = 250;
const READY_TIMEOUT_MS = 30_000;

/**
 * Run the callback once Segment is initialized. IBM's script loads it
 * asynchronously, usually after the window load event. Gives up silently when
 * it never loads (consent declined or script blocked).
 */
export function whenAnalyticsReady(callback, deadline = Date.now() + READY_TIMEOUT_MS) {
  if (window.analytics?.initialized) {
    callback();
  } else if (Date.now() < deadline) {
    setTimeout(() => whenAnalyticsReady(callback, deadline), READY_POLL_MS);
  }
}

/**
 * Call identify with the product traits and no userId: readers go by
 * anonymousId only. Should be called before any page or track event.
 */
export function identifyUser() {
  if (typeof window === 'undefined' || !window.analytics?.identify) {
    return;
  }

  const user = typeof window.analytics.user === 'function' ? window.analytics.user() : undefined;
  if (user?.id() === LEGACY_ANONYMOUS_USER_ID) {
    user.id(null);
  }

  // The IBM schema doesn't map the plan properties to identify
  const { productPlanName, productPlanType, ...traits } = getCommonProperties();

  window.analytics.identify(traits);
}

/**
 * Enhanced track function that includes common properties and the page the
 * event happened on
 */
export function trackEvent(eventName, properties = {}) {
  if (typeof window === 'undefined' || !window.analytics?.track) {
    return;
  }

  const commonProps = getCommonProperties();
  const pageProps = {
    path: window.location.pathname,
    url: window.location.href,
    pageTitle: document.title,
  };
  const mergedProperties = { ...commonProps, ...pageProps, ...properties };

  window.analytics.track(eventName, mergedProperties);
}

/**
 * Enhanced page function that includes common properties
 */
export function trackPage(name, properties = {}) {
  if (typeof window === 'undefined' || !window.analytics?.page) {
    return;
  }

  const commonProps = getCommonProperties();
  const mergedProperties = { ...commonProps, ...properties };

  window.analytics.page(name, mergedProperties);
}
