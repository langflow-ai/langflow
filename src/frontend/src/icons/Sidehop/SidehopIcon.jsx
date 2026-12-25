// The logo keeps its own dark background, so it looks the same in both themes.
const SvgSidehop = ({ isDark: _isDark = false, ...props }) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    viewBox="0 0 28 28"
    {...props}
  >
    <rect width="28" height="28" rx="7" fill="#111" />
    <rect x="10.4" y="5" width="7.2" height="3.6" fill="#fff" />
    <rect x="6.8" y="8.6" width="3.6" height="3.6" fill="#fff" />
    <rect x="10.4" y="12.2" width="7.2" height="3.6" fill="#fff" />
    <rect x="17.6" y="15.8" width="3.6" height="3.6" fill="#fff" />
    <rect x="6.8" y="19.4" width="10.8" height="3.6" fill="#fff" />
    <rect x="17.6" y="5" width="3.6" height="3.6" fill="#19E76E" />
  </svg>
);
export default SvgSidehop;
