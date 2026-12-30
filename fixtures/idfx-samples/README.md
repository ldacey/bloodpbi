# Clean-Room `.idfx` Fixture

`synthetic_idfx_multi.abf` is an MIT-licensed synthetic Analysis Services backup generated specifically for `bloodpbi` test coverage with `msmdsrv.exe` (`CombinePartitionMetadataAndData=1`).

It contains three synthetic tables (`Regions`, 2,500-row `SyntheticOrders` covering all VertiPaq column types, NULLs, and out-of-nanosecond dates `1677-09-20` through `9999-12-31`, and 0-row `EmptyItems`) plus the `OrdersToRegions` relationship, with all column, hierarchy, and relationship partitions stored as inline-metadata `.idfx` entries.
