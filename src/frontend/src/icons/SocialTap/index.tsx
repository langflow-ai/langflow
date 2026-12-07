import { forwardRef, type SVGProps } from "react";
import SocialTap from "./SocialTap";

type SocialTapIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The cube's three faces take lighter tones on a dark background.
export const SocialTapIcon = forwardRef<SVGSVGElement, SocialTapIconProps>(
  (props, ref) => <SocialTap ref={ref} {...props} />,
);
