import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

const mocks = rs.hoisted(() => ({
  pathname: "/workspace/chats/closed-state",
}));

rs.mock("next/navigation", () => ({ usePathname: () => mocks.pathname }));
rs.mock("@/components/ui/sidebar", () => ({
  useSidebar: () => ({ setOpen: rs.fn() }),
}));
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "account-a" } }),
}));
rs.mock("@/env", () => ({
  env: { NEXT_PUBLIC_STATIC_WEBSITE_ONLY: "false" },
}));

import { ArtifactTrigger } from "@/components/workspace/artifacts/artifact-trigger";
import {
  ArtifactsProvider,
  useArtifacts,
} from "@/components/workspace/artifacts/context";
import { ArtifactDraftsProvider } from "@/core/artifacts/draft-context";
import { I18nProvider } from "@/core/i18n/context";

const REPORT = "/mnt/user-data/outputs/report.md";
const IMAGE = "/mnt/user-data/outputs/chart.png";

function Probe() {
  const {
    artifacts,
    setArtifacts,
    selectedArtifact,
    open,
    select,
    clearSelection,
    setOpen,
  } = useArtifacts();
  return (
    <>
      <output data-testid="state">
        {JSON.stringify({ artifacts, selectedArtifact, open })}
      </output>
      <button onClick={() => setArtifacts([REPORT, IMAGE])}>Set files</button>
      <button
        onClick={() => {
          select(REPORT);
          setOpen(true);
        }}
      >
        Open report
      </button>
      <button onClick={clearSelection}>Back to list</button>
      <button onClick={() => setOpen(false)}>Close panel</button>
      <button onClick={() => setOpen(true)}>Open panel</button>
      <ArtifactTrigger />
    </>
  );
}

function Workspace() {
  return (
    <I18nProvider initialLocale="en-US">
      <ArtifactDraftsProvider>
        <ArtifactsProvider>
          <Probe />
        </ArtifactsProvider>
      </ArtifactDraftsProvider>
    </I18nProvider>
  );
}

function state() {
  return JSON.parse(screen.getByTestId("state").textContent ?? "{}") as {
    artifacts: string[];
    selectedArtifact: string | null;
    open: boolean;
  };
}

function storageKey() {
  return `deerflow:artifacts:v1:${encodeURIComponent(mocks.pathname)}`;
}

afterEach(() => {
  cleanup();
  window.sessionStorage.clear();
  mocks.pathname = "/workspace/chats/closed-state";
});

describe("artifacts panel close state", () => {
  it("closes the panel, clears selection, and persists both", () => {
    render(<Workspace />);
    fireEvent.click(screen.getByText("Set files"));
    fireEvent.click(screen.getByText("Open report"));

    expect(state()).toEqual({
      artifacts: [REPORT, IMAGE],
      selectedArtifact: REPORT,
      open: true,
    });

    fireEvent.click(screen.getByText("Close panel"));

    expect(state()).toEqual({
      artifacts: [REPORT, IMAGE],
      selectedArtifact: null,
      open: false,
    });
    expect(JSON.parse(window.sessionStorage.getItem(storageKey()) ?? "{}")).toEqual(
      { artifacts: [REPORT, IMAGE], selectedArtifact: null, open: false },
    );

    // The top-right trigger reopens the panel: with no selection it shows the
    // artifact list rather than replaying the closed detail view.
    fireEvent.click(screen.getByText("Open panel"));
    expect(state()).toEqual({
      artifacts: [REPORT, IMAGE],
      selectedArtifact: null,
      open: true,
    });
  });

  it("restores the remembered closed state after a reload", () => {
    const view = render(<Workspace />);
    fireEvent.click(screen.getByText("Set files"));
    fireEvent.click(screen.getByText("Open report"));
    fireEvent.click(screen.getByText("Close panel"));
    view.unmount();

    render(<Workspace />);

    expect(state()).toEqual({
      artifacts: [REPORT, IMAGE],
      selectedArtifact: null,
      open: false,
    });
  });

  it("toggles the slideover from the top-right Artifacts trigger", () => {
    render(<Workspace />);
    fireEvent.click(screen.getByText("Set files"));
    expect(state().open).toBe(false);

    fireEvent.click(screen.getByTestId("artifact-trigger"));
    expect(state().open).toBe(true);

    fireEvent.click(screen.getByTestId("artifact-trigger"));
    expect(state().open).toBe(false);
  });

  it("returns to the list without collapsing the panel", () => {
    render(<Workspace />);
    fireEvent.click(screen.getByText("Set files"));
    fireEvent.click(screen.getByText("Open report"));
    fireEvent.click(screen.getByText("Back to list"));

    expect(state()).toEqual({
      artifacts: [REPORT, IMAGE],
      selectedArtifact: null,
      open: true,
    });
  });
});
