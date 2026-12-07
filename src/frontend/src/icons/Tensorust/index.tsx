import { forwardRef, type SVGProps } from "react";
import Tensorust from "./Tensorust";

type TensorustIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark is drawn on its own dark tile, so one drawing reads on both light and
// dark backgrounds and isDark is accepted but not needed.
export const TensorustIcon = forwardRef<SVGSVGElement, TensorustIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <Tensorust ref={ref} {...props} />,
);
