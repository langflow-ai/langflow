import { identifyUser, trackPage, whenAnalyticsReady } from './analytics-helpers';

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

// Client module for tracking page views on the first load and on route changes
export function onRouteDidUpdate({location, previousLocation}) {
  if (previousLocation && location.pathname === previousLocation.pathname) {
    return;
  }

  // document.title is updated after this hook runs
  setTimeout(() => {
    const pageName = getFriendlyPageName(location.pathname);
    const properties = {
      path: location.pathname,
      url: window.location.origin + location.pathname + location.search + location.hash,
      search: location.search,
      title: document.title,
    };

    whenAnalyticsReady(() => {
      identifyUser();
      trackPage(pageName, properties);
    });
  });
}
