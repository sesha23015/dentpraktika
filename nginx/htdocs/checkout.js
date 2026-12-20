// An old purchase URL opens the original course card.
export function checkoutView({ id }) {
  location.replace("#course/" + id);
  return [];
}
