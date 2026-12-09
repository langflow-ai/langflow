const Tapline = (props) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    fill="none"
    viewBox="0 0 120 120"
    {...props}
  >
    <rect x="4" y="4" width="112" height="112" rx="30" fill="#22C55E" />
    <polyline
      points="42,40 64,60 42,80"
      fill="none"
      stroke="#06231A"
      strokeWidth="10"
      strokeLinecap="round"
      strokeLinejoin="round"
    />
    <rect x="68" y="71" width="26" height="9" rx="4.5" fill="#06231A" />
  </svg>
);
export default Tapline;
