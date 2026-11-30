import { cleanup, screen } from "@testing-library/react";
import { createStore } from "jotai";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DependenciesStatus, DependencyInfo } from "~/api";
import { ElementIds } from "~/api";
import { dependenciesStatusAtom } from "~/common/state/atoms/dependenciesStatus";
import { renderWithProviders } from "~/common/utils/renderWithProviders.tsx";

import { PiSettingsSection } from "./PiSettingsSection.tsx";

// The providers area fetches pi's authenticated providers; this section's binary rows do not depend on it.
vi.mock("./PiProvidersArea.tsx", () => ({ PiProvidersArea: (): null => null }));

const PI_VERSION_RANGE = { minVersion: "1.5.2", maxVersion: "1.5.2", recommendedVersion: "1.5.2" };
const CUSTOM_HINT =
  "Install the managed copy below, or switch Binary Source to Custom and set the path to your own pi.";

const makeInfo = (overrides: Partial<DependencyInfo>): DependencyInfo => ({ installed: false, ...overrides });

const makeStatus = (pi: DependencyInfo): DependenciesStatus => ({
  git: makeInfo({ installed: true }),
  claude: makeInfo({ installed: true }),
  pi,
  gh: makeInfo({}),
  jj: makeInfo({}),
  jjReadiness: { blocker: "NOT_INSTALLED" },
  loginShellJj: null,
  voiceModels: makeInfo({}),
});

describe("PiSettingsSection", () => {
  let store: ReturnType<typeof createStore>;

  const renderSection = (pi: DependencyInfo): void => {
    store.set(dependenciesStatusAtom, makeStatus(pi));
    renderWithProviders(<PiSettingsSection onSettingChange={vi.fn().mockResolvedValue(undefined)} />, { store });
  };

  beforeEach(() => {
    store = createStore();
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("shows a Managed pi with no managed copy as not installed, and offers the install and Custom", () => {
    renderSection(makeInfo({ installed: false, mode: "MANAGED", versionRange: PI_VERSION_RANGE }));

    expect(screen.getByTestId(ElementIds.PI_STATUS)).toHaveTextContent("Not installed");
    expect(screen.getByTestId(ElementIds.PI_INSTALL_BUTTON)).toHaveTextContent("Install pi");
    expect(screen.getByText(CUSTOM_HINT)).toBeInTheDocument();
  });

  it("offers no fix while the managed pi is installed at the pinned version", () => {
    renderSection(
      makeInfo({
        installed: true,
        mode: "MANAGED",
        source: "MANAGED",
        version: "1.5.2",
        isVersionInRange: true,
        versionRange: PI_VERSION_RANGE,
      }),
    );

    expect(screen.getByTestId(ElementIds.PI_UP_TO_DATE)).toHaveTextContent("v1.5.2 — Pinned");
    expect(screen.queryByText(CUSTOM_HINT)).not.toBeInTheDocument();
  });
});
