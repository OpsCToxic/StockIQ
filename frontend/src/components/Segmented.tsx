/**
 * The one filter and tab control across the app (Home's pill toggle): a row of options, one
 * selected. Every page's filters use it, so they look and behave the same.
 */
export function Segmented<T extends string>(props: {
  label: string;
  value: T;
  onChange: (value: T) => void;
  options: readonly (readonly [T, string, string])[];
}) {
  return (
    <div className="segmented" role="group" aria-label={props.label}>
      {props.options.map(([key, text, hint]) => (
        <button
          key={key}
          type="button"
          title={hint}
          aria-pressed={props.value === key}
          className={props.value === key ? "selected" : ""}
          onClick={() => props.onChange(key)}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

