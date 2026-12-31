"use client";

import { useState, type ComponentProps, type ComponentType, type JSX } from "react";
import type { Components, ExtraProps } from "streamdown";

import {
  ReasoningContent,
  type ReasoningContentProps,
} from "@/components/ai-elements/reasoning";
import {
  ClipboardSafeStreamdown,
  type ClipboardSafeStreamdownProps,
} from "@/components/ai-elements/streamdown";
import { cn } from "@/lib/utils";

import { streamdownRenderingPlugins } from "./plugins";
import {
  useSafeStreamdownChildren,
  useSafeStreamdownMarkdown,
} from "./safe-children";

export type StreamdownComponentOverrides = {
  [Key in keyof JSX.IntrinsicElements]?:
    | ComponentType<JSX.IntrinsicElements[Key] & ExtraProps>
    | keyof JSX.IntrinsicElements;
} & {
  inlineCode?: ComponentType<JSX.IntrinsicElements["code"] & ExtraProps>;
};

/**
 * Adapts normal intrinsic-element overrides to Streamdown's component map.
 *
 * Streamdown 2.5's public `Components` type combines those overrides with a
 * catch-all index signature whose generic props reject correctly typed React
 * components. The runtime contract still accepts this standard component map,
 * so keep the compatibility cast at this boundary instead of every caller.
 */
export function toStreamdownComponents(
  components: StreamdownComponentOverrides,
): Components {
  return components as unknown as Components;
}

/**
 * Streamdown's default image renderer wraps <img> in a <div> for hover/download
 * chrome. Markdown puts ![alt](url) inside a <p>, so that <div> becomes an
 * illegal descendant of <p> and triggers a React hydration error. Use inline-
 * only elements so both standalone and inline images produce valid HTML.
 */
export function InlineSafeImage({
  src,
  alt,
  title,
  className,
  node: _node,
  onError,
  ...props
}: ComponentProps<"img"> & { node?: unknown }) {
  // Key the failure by its source so a rewritten artifact's image renders
  // again instead of staying on the old "Image not available" fallback.
  const [failedSrc, setFailedSrc] = useState<string | Blob>();
  if (!src) return null;
  return (
    <span className="group relative my-4 inline-block max-w-full align-middle">
      {failedSrc === src ? (
        <span className="text-muted-foreground text-xs italic">
          {alt?.trim() ? alt : "Image not available"}
        </span>
      ) : (
        <img
          {...props}
          src={src}
          alt={alt ?? ""}
          title={title}
          className={cn("max-w-full rounded-lg", className)}
          onError={(event) => {
            setFailedSrc(src);
            onError?.(event);
          }}
        />
      )}
    </span>
  );
}

function withInlineSafeImage(components?: Components): Components {
  return toStreamdownComponents({
    img: InlineSafeImage,
    ...(components as StreamdownComponentOverrides | undefined),
  });
}

export function SafeStreamdown({
  children,
  plugins = streamdownRenderingPlugins,
  components,
  ...props
}: ClipboardSafeStreamdownProps) {
  const safeChildren = useSafeStreamdownChildren(children);

  return (
    <ClipboardSafeStreamdown
      plugins={plugins}
      components={withInlineSafeImage(components)}
      {...props}
    >
      {safeChildren}
    </ClipboardSafeStreamdown>
  );
}

export function SafeMessageResponse({
  children,
  className,
  plugins = streamdownRenderingPlugins,
  components,
  ...props
}: ClipboardSafeStreamdownProps) {
  const safeChildren = useSafeStreamdownChildren(children);

  // Keep this wrapper outside the registry-generated MessageResponse component.
  // That component memoizes only by children, while Streamdown's animation
  // lifecycle also needs isAnimating/animated prop changes to render.
  return (
    <ClipboardSafeStreamdown
      className={cn(
        "size-full [&>*:first-child]:mt-0 [&>*:last-child]:mb-0",
        className,
      )}
      plugins={plugins}
      components={withInlineSafeImage(components)}
      {...props}
    >
      {safeChildren}
    </ClipboardSafeStreamdown>
  );
}

export function SafeReasoningContent({
  children,
  ...props
}: ReasoningContentProps) {
  const safeChildren = useSafeStreamdownMarkdown(children);

  return <ReasoningContent {...props}>{safeChildren}</ReasoningContent>;
}
