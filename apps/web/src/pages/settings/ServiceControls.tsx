import { SearchInput } from "../../components/ui/search-input";
export function ServiceSearch({
  label,
  placeholder,
  value,
  onChange,
}: {
  label: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <SearchInput
      label={label}
      placeholder={placeholder}
      value={value}
      onChange={onChange}
      clearLabel={"清空" + label}
    />
  );
}
