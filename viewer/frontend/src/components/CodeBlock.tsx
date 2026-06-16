import { useEffect, useState } from "react"
import { Highlight, themes, type Language } from "prism-react-renderer"
import { cn } from "@/lib/utils"

function useIsDark() {
  const [isDark, setIsDark] = useState(
    () => typeof document !== "undefined" && document.documentElement.classList.contains("dark"),
  )

  useEffect(() => {
    const root = document.documentElement
    const update = () => setIsDark(root.classList.contains("dark"))
    update()
    const observer = new MutationObserver(update)
    observer.observe(root, { attributes: true, attributeFilter: ["class"] })
    return () => observer.disconnect()
  }, [])

  return isDark
}

export function CodeBlock({
  code,
  language = "python",
  className,
}: {
  code: string
  language?: Language
  className?: string
}) {
  const isDark = useIsDark()
  const theme = isDark ? themes.vsDark : themes.vsLight

  return (
    <Highlight code={code.replace(/\n$/, "")} language={language} theme={theme}>
      {({ tokens, getLineProps, getTokenProps }) => (
        <pre
          className={cn(
            "max-w-full overflow-x-auto rounded-md border bg-muted/30 p-3 text-xs leading-relaxed",
            className,
          )}
          style={{ background: "transparent" }}
        >
          <code>
            {tokens.map((line, i) => (
              <div key={i} {...getLineProps({ line })}>
                {line.map((token, key) => (
                  <span key={key} {...getTokenProps({ token })} />
                ))}
              </div>
            ))}
          </code>
        </pre>
      )}
    </Highlight>
  )
}
