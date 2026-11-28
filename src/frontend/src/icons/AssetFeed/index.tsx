import type React from "react";
import { forwardRef } from "react";
import SvgAssetFeed from "./AssetFeedIcon";

// The glyph is drawn in currentColor, so it follows the text colour of the
// light and dark themes; isDark is accepted but not needed.
export const AssetFeedIcon = forwardRef<
  SVGSVGElement,
  React.SVGProps<SVGSVGElement> & { isDark?: boolean }
>((props, ref) => {
  return <SvgAssetFeed ref={ref} {...props} />;
});
