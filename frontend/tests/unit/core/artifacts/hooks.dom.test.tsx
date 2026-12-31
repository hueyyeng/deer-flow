import { afterEach, beforeEach, describe, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { PropsWithChildren } from "react";

rs.mock("@/components/workspace/messages/context", () => ({
  useThread: rs.fn(),
}));

rs.mock("@/core/artifacts/loader", () => ({
  loadArtifactContent: rs.fn(),
  loadArtifactContentFromToolCall: rs.fn(),
}));

import { useThread } from "@/components/workspace/messages/context";
import { useArtifactContent } from "@/core/artifacts/hooks";
import { loadArtifactContent } from "@/core/artifacts/loader";

const mockedUseThread = rs.mocked(useThread);
const mockedLoadArtifactContent = rs.mocked(loadArtifactContent);
const filepath = "/mnt/user-data/outputs/report.md";

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  return function QueryWrapper({ children }: PropsWithChildren) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  };
}

describe("useArtifactContent", () => {
  beforeEach(() => {
    mockedUseThread.mockReturnValue({
      thread: { isLoading: false, messages: [] },
      isMock: false,
    } as never);
    mockedLoadArtifactContent.mockImplementation(async ({ full }) => ({
      content: full ? "complete report" : "preview",
      url: filepath,
      sha256: undefined,
      truncated: !full,
      previewBytes: full ? 15 : 7,
      totalBytes: 15,
    }));
  });

  afterEach(() => {
    cleanup();
    mockedUseThread.mockReset();
    mockedLoadArtifactContent.mockReset();
  });

  it("refetches the open artifact when a tool write starts and completes", async () => {
    let content = "v1";
    mockedLoadArtifactContent.mockImplementation(async () => ({
      content,
      url: filepath,
      sha256: undefined,
      truncated: false,
      previewBytes: content.length,
      totalBytes: content.length,
    }));

    const { result, rerender } = renderHook(
      () => useArtifactContent({ filepath, threadId: "thread-a", enabled: true }),
      { wrapper: createWrapper() },
    );
    await waitFor(() => {
      expect(result.current.content).toBe("v1");
    });

    const writeCall = {
      type: "ai",
      id: "msg-ai-write",
      content: "",
      tool_calls: [
        {
          id: "call-write",
          name: "write_file",
          type: "tool_call",
          args: { path: filepath, content: "v2" },
        },
      ],
    };
    content = "v2";
    mockedUseThread.mockReturnValue({
      thread: { isLoading: true, messages: [writeCall] },
      isMock: false,
    } as never);
    rerender();
    await waitFor(() => {
      expect(result.current.content).toBe("v2");
    });

    content = "v3";
    mockedUseThread.mockReturnValue({
      thread: {
        isLoading: true,
        messages: [
          writeCall,
          {
            type: "tool",
            id: "msg-tool-write",
            tool_call_id: "call-write",
            name: "write_file",
            content: "OK",
          },
        ],
      },
      isMock: false,
    } as never);
    rerender();
    await waitFor(() => {
      expect(result.current.content).toBe("v3");
    });
  });

  it("keeps a full-content request scoped to its thread", async () => {
    const { result, rerender } = renderHook(
      ({ threadId }: { threadId: string }) =>
        useArtifactContent({ filepath, threadId, enabled: true }),
      {
        initialProps: { threadId: "thread-a" },
        wrapper: createWrapper(),
      },
    );

    await waitFor(() => {
      expect(mockedLoadArtifactContent).toHaveBeenLastCalledWith({
        filepath,
        threadId: "thread-a",
        isMock: false,
        full: false,
        signal: expect.any(AbortSignal),
      });
    });

    act(() => {
      result.current.loadFullContent();
    });

    await waitFor(() => {
      expect(mockedLoadArtifactContent).toHaveBeenLastCalledWith({
        filepath,
        threadId: "thread-a",
        isMock: false,
        full: true,
        signal: expect.any(AbortSignal),
      });
    });

    rerender({ threadId: "thread-b" });

    await waitFor(() => {
      expect(mockedLoadArtifactContent).toHaveBeenLastCalledWith({
        filepath,
        threadId: "thread-b",
        isMock: false,
        full: false,
        signal: expect.any(AbortSignal),
      });
    });
  });
});
