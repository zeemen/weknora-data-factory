import type { AttributeField, BatchAttributes, CatalogOptions, PurposeType } from "../lib/types";

/** 按用途挑一组默认属性，让人打开表单就有可用的取值，而不是面对一堆空下拉。 */
export function buildDefaultAttributes(
  purpose: PurposeType,
  options: CatalogOptions,
): BatchAttributes {
  const result: BatchAttributes = {};
  for (const field of options.attribute_fields[purpose] ?? []) {
    if (field.options?.length) {
      result[field.key] = field.options[0];
    }
  }
  if (purpose === "education_tutoring") {
    result.edition = "2025 版";
    result.province = "江苏";
    result.grade = "初二";
    result.subject = "数学";
    result.publisher = "江苏凤凰教育出版社";
  }
  return result;
}

export function AttributeInput({
  field,
  value,
  onChange,
  idPrefix = "attribute",
}: {
  field: AttributeField;
  value: string;
  onChange: (value: string) => void;
  idPrefix?: string;
}) {
  const id = `${idPrefix}-${field.key}`;
  return (
    <label htmlFor={id}>
      <span className="field-label">
        {field.label}
        {field.required && <span className="ml-1 text-danger">*</span>}
      </span>
      {field.hint && <span className="block text-[11px] text-muted">{field.hint}</span>}
      {field.options ? (
        <select
          id={id}
          className="field"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          required={field.required}
        >
          {field.options.map((option) => (
            <option key={option} value={option}>
              {option}
            </option>
          ))}
        </select>
      ) : (
        <input
          id={id}
          className="field"
          value={value}
          placeholder={field.placeholder || `填写${field.label}`}
          onChange={(event) => onChange(event.target.value)}
          required={field.required}
        />
      )}
    </label>
  );
}
