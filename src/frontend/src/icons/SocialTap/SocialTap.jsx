const SocialTap = ({ isDark = false, ...props }) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    fill="none"
    viewBox="0 0 32 32"
    {...props}
  >
    <path
      fill={isDark ? "#8C929D" : "#0B0B0D"}
      d="M16 2.1L26.84 8.36L16 14.61L5.16 8.36Z"
    />
    <path
      fill={isDark ? "#ECECF1" : "#2B2E35"}
      d="M3.96 10.44L14.8 16.69L14.8 29.21L8.81 25.75L3.96 27.95L3.96 17.35Z"
    />
    <path
      fill={isDark ? "#A9AEB8" : "#5B606B"}
      d="M28.04 10.44L28.04 22.95L17.2 29.21L17.2 16.69Z"
    />
  </svg>
);

export default SocialTap;
