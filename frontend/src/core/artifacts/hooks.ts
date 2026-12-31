import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useThread } from "@/components/workspace/messages/context";
import { getToolCalls } from "@/core/messages/tool-calls";

import { loadArtifactContent, loadArtifactContentFromToolCall } from "./loader";

const ARTIFACT_WRITE_TOOL_NAMES = new Set(["write_file", "str_replace"]);

// Return a stable token for the newest tool write that touches this artifact.
// It changes again when that call's result arrives, so the open preview refetches
// while a run is still streaming without polling when the workspace is idle.
function getLatestArtifactWriteTick(
  messages: readonly unknown[],
  filepath: string,
): string | undefined {
  const completedToolCallIds = new Set<string>();
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (typeof message !== "object" || message === null) continue;
    const record = message as Record<string, unknown>;
    if (record.type === "tool") {
      if (typeof record.tool_call_id === "string") {
        completedToolCallIds.add(record.tool_call_id);
      }
      continue;
    }
    if (record.type !== "ai") continue;
    for (const call of getToolCalls(record)) {
      if (!ARTIFACT_WRITE_TOOL_NAMES.has(call.name)) continue;
      const args =
        typeof call.args === "object" && call.args !== null
          ? (call.args as Record<string, unknown>)
          : undefined;
      if (args?.path !== filepath) continue;
      const id = call.id ?? "";
      return `${id}:${completedToolCallIds.has(id) ? "result" : "call"}`;
    }
  }
  return undefined;
}

export function useArtifactContent({
  filepath,
  threadId,
  enabled,
}: {
  filepath: string;
  threadId: string;
  enabled?: boolean;
}) {
  const isWriteFile = useMemo(() => {
    return filepath.startsWith("write-file:");
  }, [filepath]);
  const { thread, isMock } = useThread();
  const [fullContentSelection, setFullContentSelection] = useState<{
    filepath: string;
    threadId: string;
  } | null>(null);
  const fullContentRequested =
    fullContentSelection?.filepath === filepath &&
    fullContentSelection.threadId === threadId;
  const content = useMemo(() => {
    if (isWriteFile) {
      return loadArtifactContentFromToolCall({ url: filepath, thread });
    }
    return null;
  }, [filepath, isWriteFile, thread]);

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["artifact", filepath, threadId, isMock, fullContentRequested],
    queryFn: ({ signal }) => {
      return loadArtifactContent({
        filepath,
        threadId,
        isMock,
        full: fullContentRequested,
        signal,
      });
    },
    enabled,
    staleTime: 0,
    refetchOnWindowFocus: true,
  });

  // Refetch once when the run settles so edits made during the run are
  // visible without a manual reload.
  const wasLoadingRef = useRef(thread.isLoading);
  useEffect(() => {
    const wasLoading = wasLoadingRef.current;
    wasLoadingRef.current = thread.isLoading;
    if (wasLoading && !thread.isLoading && enabled && !isWriteFile) {
      void refetch().catch(() => undefined);
    }
  }, [enabled, isWriteFile, refetch, thread.isLoading]);

  const writeTick = useMemo(
    () =>
      isWriteFile
        ? undefined
        : getLatestArtifactWriteTick(thread.messages, filepath),
    [filepath, isWriteFile, thread.messages],
  );
  const lastWriteRef = useRef({ filepath, tick: writeTick });
  useEffect(() => {
    const previous = lastWriteRef.current;
    lastWriteRef.current = { filepath, tick: writeTick };
    if (previous.filepath !== filepath || previous.tick === writeTick) {
      return;
    }
    if (!enabled || isWriteFile) {
      return;
    }
    void refetch().catch(() => undefined);
  }, [enabled, filepath, isWriteFile, refetch, writeTick]);

  const loadFullContent = useCallback(() => {
    setFullContentSelection({ filepath, threadId });
  }, [filepath, threadId]);

  return {
    content: isWriteFile ? content : data?.content,
    url: isWriteFile ? undefined : data?.url,
    sha256: isWriteFile ? undefined : data?.sha256,
    truncated: isWriteFile ? false : (data?.truncated ?? false),
    previewBytes: isWriteFile ? undefined : data?.previewBytes,
    totalBytes: isWriteFile ? undefined : data?.totalBytes,
    fullContentRequested,
    loadFullContent,
    isLoading,
    error,
  };
}

/**
 * Artifact content for the standalone viewer route.
 *
 * Deliberately separate from ``useArtifactContent``: that hook reads the live
 * thread stream through ``useThread`` so it can refetch when a run settles,
 * and the viewer window has no thread context to read. The query key matches
 * so both share the cache when they happen to run in the same document.
 */
export function useStandaloneArtifactContent({
  filepath,
  threadId,
  isMock = false,
}: {
  filepath: string;
  threadId: string;
  isMock?: boolean;
}) {
  const [fullContentSelection, setFullContentSelection] = useState<{
    filepath: string;
    threadId: string;
  } | null>(null);
  const fullContentRequested =
    fullContentSelection?.filepath === filepath &&
    fullContentSelection.threadId === threadId;

  const { data, isLoading, error } = useQuery({
    queryKey: ["artifact", filepath, threadId, isMock, fullContentRequested],
    queryFn: ({ signal }) =>
      loadArtifactContent({
        filepath,
        threadId,
        isMock,
        full: fullContentRequested,
        signal,
      }),
    staleTime: 0,
    refetchOnWindowFocus: true,
  });

  const loadFullContent = useCallback(() => {
    setFullContentSelection({ filepath, threadId });
  }, [filepath, threadId]);

  return {
    content: data?.content,
    url: data?.url,
    svgImageUrl: data?.svgImageUrl,
    truncated: data?.truncated ?? false,
    previewBytes: data?.previewBytes,
    totalBytes: data?.totalBytes,
    fullContentRequested,
    loadFullContent,
    isLoading,
    error,
  };
}
