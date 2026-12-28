import siteConfig from '@generated/docusaurus.config';
import { identifyUser, trackPage, whenAnalyticsReady } from './analytics-helpers';

const TITLE_POLL_MS = 50;
const TITLE_TIMEOUT_MS = 2_000;

/**
 * Get friendly page name from pathname
 */
function getFriendlyPageName(pathname) {
  // Remove leading/trailing slashes
  const cleanPath = pathname.replace(/^\/+|\/+$/g, '');

  // Handle root/home page
  if (!cleanPath) {
    return 'Home';
  }

  // Split by slash and capitalize each segment
  const segments = cleanPath.split('/');
  const formattedSegments = segments.map(segment => {
    // Replace hyphens with spaces and capitalize
    return segment
      .split('-')
      .map(word => word.charAt(0).toUpperCase() + word.slice(1))
      .join(' ');
  });

  return formattedSegments.join(' > ');
}

/**
 * Run the callback once the document no longer shows the site title.
 * react-helmet-async can write a frame with only the site-level <Head> mounted,
 * while a page hydrates or a navigation renders: the document then shows the
 * site title until the page's own <Head> is written, one or more frames later.
 * Stops waiting after TITLE_TIMEOUT_MS, for a page whose title is the site title.
 */
function whenPageTitleSet(callback, deadline = Date.now() + TITLE_TIMEOUT_MS) {
  if (document.title !== siteConfig.title || Date.now() >= deadline) {
    callback();
  } else {
    setTimeout(() => whenPageTitleSet(callback, deadline), TITLE_POLL_MS);
  }
}

/**
 * Run the callback once the document carries the title of the page opened.
 * After a navigation the document still shows the previous page's title:
 * react-helmet-async replaces it in an animation frame requested while the
 * route renders, so a task queued from a later frame callback runs after it.
 * The first load starts from the title in the HTML.
 */
function afterTitleUpdate(isNavigation, callback) {
  if (isNavigation) {
    requestAnimationFrame(() => setTimeout(() => whenPageTitleSet(callback)));
  } else {
    whenPageTitleSet(callback);
  }
}

// Sends the page view still waiting for its title, if any.
let sendPendingPageView = () => {};

// Client module for tracking page views on the first load and on route changes
export function onRouteDidUpdate({location, previousLocation}) {
  if (previousLocation && location.pathname === previousLocation.pathname) {
    return;
  }

  // The reader moved on before the title was written: send that page view now,
  // or it would pick up the title of the page being opened.
  sendPendingPageView();

  const isNavigation = Boolean(previousLocation);
  const previousTitle = document.title;
  let sent = false;
  const sendPageView = (title = document.title) => {
    if (sent) {
      return;
    }
    sent = true;

    const pageName = getFriendlyPageName(location.pathname);
    const properties = {
      path: location.pathname,
      url: window.location.origin + location.pathname + location.search + location.hash,
      search: location.search,
      title,
    };

    whenAnalyticsReady(() => {
      identifyUser();
      trackPage(pageName, properties);
    });
  };

  // Sent ahead of time after a navigation, the document may still show the
  // previous page's title. The site title stands in for the one never written.
  sendPendingPageView = () =>
    sendPageView(isNavigation && document.title === previousTitle ? siteConfig.title : document.title);
  afterTitleUpdate(isNavigation, () => sendPageView());
}
