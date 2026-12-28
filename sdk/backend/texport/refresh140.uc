// The source of refresh140.upk, for reference. A bake for 1.40 puts this class into each map package.
// 1.40 fills its map list one time at the start, before it reads the DLC packages. This class fills the list again.
class FoxDLC_MapRefresh extends UIResourceDataProvider
	config(MapInfo);

event InitializeProvider(bool bIsEditor)
{
	local FoxDataStore_MenuItems DS;
	local array<UIResourceDataProvider> TmpArr;

	DS = FoxDataStore_MenuItems(class'UIInteraction'.static.GetDataStoreClient().FindDataStore('FoxMenuItems'));
	if (DS != None)
	{
		DS.GetAllResourceDataProviders(class'FoxDataProvider_MapInfo', TmpArr);
		if (DS.MapProviders.Length < TmpArr.Length)
			DS.MapProviders = TmpArr;
	}
}
