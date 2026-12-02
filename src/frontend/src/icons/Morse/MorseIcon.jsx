const SvgMorse = ({ isDark, ...props }) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    viewBox="-12 -12 24 24"
    {...props}
  >
    <path
      d="M-0.8 -12C-0.8 -7 -5.8 -2 -10.8 -2C-5.8 -2 -0.8 3 -0.8 8Z"
      fill={isDark ? "#F1F2F4" : "#1A1D23"}
    />
    <path
      d="M0.8 -8C0.8 -3 5.8 2 10.8 2C5.8 2 0.8 7 0.8 12Z"
      fill={isDark ? "#F1F2F4" : "#1A1D23"}
    />
  </svg>
);
export default SvgMorse;
