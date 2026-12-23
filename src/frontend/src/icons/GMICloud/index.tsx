import type React from "react";
import { forwardRef } from "react";
import SvgGMICloud from "./GMICloudIcon";

export const GMICloudIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{}>
>((props, ref) => {
  return <SvgGMICloud ref={ref} {...props} />;
});
