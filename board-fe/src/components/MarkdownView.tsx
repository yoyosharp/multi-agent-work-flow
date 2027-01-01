import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Render markdown an toàn: KHÔNG dùng rehype-raw, nên HTML thô trong
 * markdown bị bỏ qua (chỉ render dạng text), chặn XSS từ artifact.
 */
export function MarkdownView({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => {
            const safe =
              href &&
              !/^\s*javascript:/i.test(href) &&
              !/^\s*data:/i.test(href)
                ? href
                : undefined;
            return (
              <a href={safe} rel="noreferrer noopener" target="_blank">
                {children}
              </a>
            );
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}