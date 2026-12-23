/**
 * Curated but not private (`curated.everyone`: EngineDesign, star-openrocket,
 * feed-twin). The third tab is Everyone, for everyone, not Other for admins:
 * the rest of the team's designs, searchable by name or person, each with
 * Request edit and Copy. pid-designer (private) keeps Other, admins only.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChangeModal } from '../src/ChangeModal';
import type { BrowseGroup, DesignMeta } from '../src/api';

const noop = async () => {};

const TREE: BrowseGroup[] = [
  {
    owner: 'alice@berkeley.edu', ownerName: 'Alice',
    designs: [
      { id: 'doublet', name: 'Ethalox doublet', updatedAt: null, editable: false, star: false, requestedByMe: false },
      { id: 'pintle', name: 'Pintle study', updatedAt: null, editable: false, star: false, requestedByMe: true },
    ],
  },
  {
    owner: 'carol@berkeley.edu', ownerName: 'Carol',
    designs: [{ id: 'nozzle', name: 'Nozzle', updatedAt: null, editable: false, star: false, requestedByMe: false }],
  },
];

const MINE: DesignMeta = {
  id: 'mine', name: 'My design', createdAt: '', updatedAt: '', owner: 'bob@berkeley.edu', mine: true,
  editable: true, star: false, canManage: true,
};

function dialog({ everyone = true, isAdmin = false } = {}) {
  const onRequest = vi.fn(async () => {});
  const onStar = vi.fn(async () => {});
  const browse = vi.fn(async () => TREE);
  render(
    <ChangeModal
      open
      onClose={() => {}}
      api={{ browse, list: async () => [], listUsers: async () => [] } as never}
      noun="design"
      documents={[MINE]}
      activeKey={null}
      onSelect={() => {}}
      onCreate={noop}
      onRename={noop}
      onShare={noop}
      onLeave={noop}
      onCopy={noop}
      featured={{ featured: null, isAdmin, curated: true, private: !everyone }}
      onFeature={noop}
      curated={{ onStar, onRequest, onAnswer: noop, everyone }}
    />,
  );
  return { onRequest, onStar, browse };
}

describe('ChangeModal, Everyone', () => {
  it('offers Everyone to a non-admin, and asks to edit from it', async () => {
    const { onRequest, browse } = dialog();
    fireEvent.click(screen.getByRole('button', { name: 'Everyone' }));
    fireEvent.click(await screen.findByRole('button', { name: /Alice/ }));
    expect(screen.getByText('Ethalox doublet')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Requested' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Request edit' }));
    await waitFor(() =>
      expect(onRequest).toHaveBeenCalledWith({ id: 'doublet', owner: 'alice@berkeley.edu' }, true),
    );
    // The tree is re-read, so the row turns to Requested.
    await waitFor(() => expect(browse).toHaveBeenCalledTimes(2));
  });

  it('searches by design name and by person, across owners', async () => {
    dialog();
    fireEvent.click(screen.getByRole('button', { name: 'Everyone' }));
    const box = await screen.findByLabelText('Search designs or people');
    fireEvent.change(box, { target: { value: 'nozz' } });
    expect(screen.getByText('Nozzle')).toBeInTheDocument();
    expect(screen.queryByText('Ethalox doublet')).not.toBeInTheDocument();
    fireEvent.change(box, { target: { value: 'alice' } });
    expect(screen.getByText('Ethalox doublet')).toBeInTheDocument();
    expect(screen.getByText('Pintle study')).toBeInTheDocument();
    expect(screen.queryByText('Nozzle')).not.toBeInTheDocument();
  });

  it('lets an admin star a design from Everyone', async () => {
    const { onStar } = dialog({ isAdmin: true });
    fireEvent.click(screen.getByRole('button', { name: 'Everyone' }));
    fireEvent.change(await screen.findByLabelText('Search designs or people'), { target: { value: 'nozzle' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add to STAR' }));
    await waitFor(() =>
      expect(onStar).toHaveBeenCalledWith({ id: 'nozzle', owner: 'carol@berkeley.edu' }, true),
    );
  });

  it('keeps pid-designer as it was: no third tab for a non-admin, no browse', () => {
    const { browse } = dialog({ everyone: false });
    expect(screen.queryByRole('button', { name: 'Everyone' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Other' })).not.toBeInTheDocument();
    expect(browse).not.toHaveBeenCalled();
  });
});
