const SvgPhaseRouter = ({ isDark, ...props }) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    viewBox="0 0 64 64"
    {...props}
  >
    <rect width="64" height="64" rx="12" fill="#00040f" />
    <circle
      cx="32"
      cy="32"
      r="17"
      fill="none"
      stroke="#4da3ff"
      strokeWidth="3"
      opacity=".45"
    />
    <circle cx="32" cy="32" r="9" fill="#4da3ff" />
  </svg>
);
export default SvgPhaseRouter;
