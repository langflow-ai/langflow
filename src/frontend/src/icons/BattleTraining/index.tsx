import { forwardRef, type SVGProps } from "react";
import BattleTraining from "./BattleTraining";

type BattleTrainingIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

// The mark paints its own dark tile and amber glyph, so one drawing reads on
// both light and dark backgrounds and isDark is accepted but not needed.
export const BattleTrainingIcon = forwardRef<
  SVGSVGElement,
  BattleTrainingIconProps
>(({ isDark: _isDark, ...props }, ref) => (
  <BattleTraining ref={ref} {...props} />
));
