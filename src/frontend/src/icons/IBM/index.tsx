import React, { forwardRef } from "react";
import SvgDB2 from "./db2/DB2";
import SvgIBM from "./ibm/IBM";
import SvgWatsonxAI from "./watsonx/WatsonxAI";
import SvgWatsonxOrchestrate from "./watsonx/WatsonxOrchestrate";

export { IBMBobIcon } from "./bob/IBMBob";

export const WatsonxAiIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{}>
>((props, ref) => {
  return <SvgWatsonxAI ref={ref} {...props} />;
});

// watsonx.data shares the watsonx family mark; registered under its own name so
// the palette can style / swap it independently later.
export const WatsonxDataIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{ isDark?: boolean }>
>((props, ref) => {
  return <SvgWatsonxAI ref={ref} {...props} />;
});

export const WatsonxOrchestrateIcon = forwardRef<
  SVGSVGElement,
  React.PropsWithChildren<{}>
>((props, ref) => {
  return <SvgWatsonxOrchestrate ref={ref} {...props} />;
});

export const IBMIcon = forwardRef<SVGSVGElement, React.PropsWithChildren<{}>>(
  (props, ref) => {
    return <SvgIBM ref={ref} {...props} />;
  },
);

export const DB2Icon = forwardRef<SVGSVGElement, React.PropsWithChildren<{}>>(
  (props, ref) => {
    return <SvgDB2 ref={ref} {...props} />;
  },
);
