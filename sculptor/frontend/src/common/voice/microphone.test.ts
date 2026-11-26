import { describe, expect, it } from "vitest";

import { describeMicrophoneError, isMicrophoneAllowedByFrame } from "./microphone.ts";

const named = (name: string, message = ""): Error => Object.assign(new Error(message), { name });

describe("describeMicrophoneError", () => {
  it("tells a frame that was never given the microphone from a user who blocked it", () => {
    expect(
      describeMicrophoneError({ error: named("NotAllowedError"), isAllowedByFrame: false, isDesktopApp: false }),
    ).toMatchObject({ kind: "frame_blocked", canRetry: false });
    expect(
      describeMicrophoneError({ error: named("NotAllowedError"), isAllowedByFrame: true, isDesktopApp: false }),
    ).toMatchObject({ kind: "blocked", canRetry: false });
  });

  it("points a browser at its site settings and the desktop app at the system's privacy settings", () => {
    const inBrowser = describeMicrophoneError({
      error: named("NotAllowedError"),
      isAllowedByFrame: undefined,
      isDesktopApp: false,
    });
    expect(inBrowser.message).toMatch(/site settings/);
    const inApp = describeMicrophoneError({
      error: named("NotAllowedError"),
      isAllowedByFrame: undefined,
      isDesktopApp: true,
    });
    expect(inApp.message).toMatch(/Privacy & Security > Microphone/);
    expect(inApp.message).not.toMatch(/site settings/);
  });

  it("tells a missing microphone from a busy one, both worth a retry", () => {
    expect(
      describeMicrophoneError({ error: named("NotFoundError"), isAllowedByFrame: undefined, isDesktopApp: true }),
    ).toMatchObject({ kind: "missing", canRetry: true });
    expect(
      describeMicrophoneError({ error: named("NotReadableError"), isAllowedByFrame: undefined, isDesktopApp: true }),
    ).toMatchObject({ kind: "busy", canRetry: true });
  });

  it("carries an unknown failure's own words", () => {
    expect(
      describeMicrophoneError({
        error: new Error("worklet exploded"),
        isAllowedByFrame: undefined,
        isDesktopApp: true,
      }),
    ).toEqual({
      kind: "failed",
      message: "The microphone couldn't be started: worklet exploded.",
      canRetry: true,
    });
    expect(describeMicrophoneError({ error: undefined, isAllowedByFrame: undefined, isDesktopApp: true }).message).toBe(
      "The microphone couldn't be started: unknown error.",
    );
  });

  it("reads the frame's permission where the browser offers it", () => {
    expect(isMicrophoneAllowedByFrame({})).toBeUndefined();
    const document = { featurePolicy: { allowsFeature: (feature: string): boolean => feature === "microphone" } };
    expect(isMicrophoneAllowedByFrame(document)).toBe(true);
  });
});
