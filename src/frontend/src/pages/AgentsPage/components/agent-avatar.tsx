import { cn } from "@/utils/utils";
import { pictureUrl, resolvePicture } from "./avatar-pictures";

/** Where an agent is in a reply; drives the chat UI, not the avatar. */
export type AgentPresence = "idle" | "thinking" | "speaking";

interface AgentAvatarProps {
  seed: string;
  /** A profile picture path ("People/People Avatar-01-05.svg"). */
  picture?: string | null;
  size?: number;
  className?: string;
}

/** An agent's face: the same illustrated profile pictures users have. */
export default function AgentAvatar({
  seed,
  picture,
  size = 40,
  className,
}: AgentAvatarProps) {
  const resolved = resolvePicture(seed, picture);
  return (
    <img
      src={pictureUrl(resolved)}
      alt=""
      aria-hidden="true"
      width={size}
      height={size}
      draggable={false}
      className={cn("shrink-0 rounded-full", className)}
      style={{ width: size, height: size }}
      data-testid="agent-avatar"
      data-picture={resolved}
    />
  );
}
