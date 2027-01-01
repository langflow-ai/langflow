import { forwardRef, type SVGProps } from "react";
import ReplyNodes from "./ReplyNodes";

type ReplyNodesIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark is a dark node graph on its own brand-coloured tile, so one drawing reads
// on both light and dark backgrounds and isDark is accepted but not needed.
export const ReplyNodesIcon = forwardRef<SVGSVGElement, ReplyNodesIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <ReplyNodes ref={ref} {...props} />,
);
