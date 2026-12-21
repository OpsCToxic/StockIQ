import { createContext, useContext } from "react";

/** Opens the company sheet for a company id (an entity id); provided by CompanySheetProvider. */
export const OpenCompany = createContext<(companyId: number) => void>(() => {});

export function useOpenCompany(): (companyId: number) => void {
  return useContext(OpenCompany);
}
