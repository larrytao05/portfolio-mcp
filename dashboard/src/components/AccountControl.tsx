import { useContext } from "react";
import { AccountSlot } from "./accountSlot";

export function AccountControl() {
  const control = useContext(AccountSlot);
  return control ? <div className="rail-account">{control}</div> : null;
}
